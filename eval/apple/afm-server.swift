// Test bridge: serves Apple's on-device model (FoundationModels) and NaturalLanguage embeddings behind the
// OpenAI-compatible endpoints the engine's client already speaks, so the eval harness can score them like any
// other model. Not production code (no keep-alive, one request per connection).
//
// Build: swiftc -parse-as-library -O eval/apple/afm-server.swift -o eval/apple/afm-server
// Run:   PORT=8093 AFM_GUARDRAILS=default|permissive eval/apple/afm-server
//
// Endpoints: GET /health, GET /v1/models, GET /stats, POST /v1/chat/completions (response_format json_schema →
// DynamicGenerationSchema, greedy sampling), POST /v1/embeddings (NLContextualEmbedding, mean-pooled).

import Foundation
import FoundationModels
import NaturalLanguage
import Network

let env = ProcessInfo.processInfo.environment
let port = UInt16(env["PORT"] ?? "8093") ?? 8093
let permissive = env["AFM_GUARDRAILS"] == "permissive"
let osBuild: String = {
  var size = 0
  sysctlbyname("kern.osversion", nil, &size, nil, 0)
  var buf = [CChar](repeating: 0, count: size)
  sysctlbyname("kern.osversion", &buf, &size, nil, 0)
  return String(cString: buf)
}()
let osVersion = ProcessInfo.processInfo.operatingSystemVersionString

// ---- stats ---------------------------------------------------------------------------------------------------
final class Stats: @unchecked Sendable {
  private let lock = NSLock()
  private var counters: [String: Int] = [:]
  private var active = 0
  private var maxActive = 0
  private var genSeconds = 0.0
  private var outTokens = 0
  private var inTokens = 0
  func bump(_ k: String) { lock.lock(); counters[k, default: 0] += 1; lock.unlock() }
  func enter() { lock.lock(); active += 1; maxActive = max(maxActive, active); lock.unlock() }
  func leave() { lock.lock(); active -= 1; lock.unlock() }
  func gen(_ s: Double, _ i: Int, _ o: Int) { lock.lock(); genSeconds += s; inTokens += i; outTokens += o; lock.unlock() }
  func json() -> [String: Any] {
    lock.lock(); defer { lock.unlock() }
    return ["counters": counters, "active": active, "max_active": maxActive, "gen_seconds": genSeconds,
            "input_tokens": inTokens, "output_tokens": outTokens]
  }
}
let stats = Stats()

// ---- GeneratedContent as an order-preserving JSON reader --------------------------------------------------------
extension GeneratedContent {
  subscript(_ k: String) -> GeneratedContent? {
    if case let .structure(p, _) = kind { return p[k] }
    return nil
  }
  var orderedKeys: [String] { if case let .structure(_, o) = kind { return o }; return [] }
  var str: String? { if case let .string(s) = kind { return s }; return nil }
  var num: Double? { if case let .number(n) = kind { return n }; return nil }
  var arr: [GeneratedContent]? { if case let .array(a) = kind { return a }; return nil }
}

// ---- JSON Schema → DynamicGenerationSchema --------------------------------------------------------------------
struct SchemaError: Error, CustomStringConvertible { let description: String }

func dynamic(_ s: GeneratedContent, name: String) throws -> DynamicGenerationSchema {
  let type = s["type"]?.str ?? (s["properties"] != nil ? "object" : "string")
  let desc = s["description"]?.str
  switch type {
  case "object":
    let props = s["properties"]
    let required = Set((s["required"]?.arr ?? []).compactMap { $0.str })
    let keys = props?.orderedKeys ?? []
    return DynamicGenerationSchema(name: name, description: desc, properties: try keys.map { k in
      DynamicGenerationSchema.Property(name: k, description: props![k]!["description"]?.str,
                                       schema: try dynamic(props![k]!, name: "\(name)_\(k)"),
                                       isOptional: !required.contains(k))
    })
  case "array":
    let items = try dynamic(s["items"] ?? GeneratedContent(json: "{\"type\":\"string\"}"), name: "\(name)_item")
    return DynamicGenerationSchema(arrayOf: items, minimumElements: s["minItems"]?.num.map { Int($0) },
                                   maximumElements: s["maxItems"]?.num.map { Int($0) })
  case "string":
    if let e = s["enum"]?.arr { return DynamicGenerationSchema(name: name, description: desc, anyOf: e.compactMap { $0.str }) }
    return DynamicGenerationSchema(type: String.self)  // maxLength has no equivalent: the token budget bounds it
  case "boolean": return DynamicGenerationSchema(type: Bool.self)
  case "integer": return DynamicGenerationSchema(type: Int.self)
  case "number": return DynamicGenerationSchema(type: Double.self)
  default: throw SchemaError(description: "unsupported type \(type)")
  }
}

// ---- chat ----------------------------------------------------------------------------------------------------
let chatModel = SystemLanguageModel(useCase: .general, guardrails: permissive ? .permissiveContentTransformations : .default)
let textFallback = env["AFM_FALLBACK"] != "off"
// permissive guardrails apply to plain-text generation only, which is what the fallback uses
let fallbackModel = SystemLanguageModel(useCase: .general, guardrails: .permissiveContentTransformations)

func errorKind(_ e: Error) -> String {
  if let le = e as? LanguageModelError {
    switch le {
    case .contextSizeExceeded: return "context_size_exceeded"
    case .rateLimited: return "rate_limited"
    case .guardrailViolation: return "guardrail_violation"
    case .refusal: return "refusal"
    case .unsupportedLanguageOrLocale: return "unsupported_language"
    case .unsupportedGenerationGuide: return "unsupported_guide"
    case .timeout: return "timeout"
    default: return "lm_other"
    }
  }
  if let ge = e as? LanguageModelSession.GenerationError {
    switch ge {
    case .exceededContextWindowSize: return "context_size_exceeded"
    case .guardrailViolation: return "guardrail_violation"
    case .unsupportedLanguageOrLocale: return "unsupported_language"
    case .rateLimited: return "rate_limited"
    case .refusal: return "refusal"
    case .decodingFailure: return "decoding_failure"
    default: return "generation_other"
    }
  }
  return "other"
}

func chat(_ body: GeneratedContent) async -> (Int, [String: Any]) {
  var system = "", user = ""
  for m in body["messages"]?.arr ?? [] {
    let c = m["content"]?.str ?? ""
    if m["role"]?.str == "system" { system += c } else { user += (user.isEmpty ? "" : "\n\n") + c }
  }
  let maxTokens = body["max_tokens"]?.num.map { Int($0) }
  let opts = GenerationOptions(samplingMode: .greedy, maximumResponseTokens: maxTokens)
  let session = LanguageModelSession(model: chatModel, instructions: system)
  let t0 = Date()
  stats.enter(); defer { stats.leave() }
  do {
    var content: String
    var usage: LanguageModelSession.Usage
    if let raw = body["response_format"]?["json_schema"]?["schema"] {
      let schema = try GenerationSchema(root: try dynamic(raw, name: "result"), dependencies: [])
      do {
        let r = try await session.respond(to: user, schema: schema, includeSchemaInPrompt: true, options: opts)
        content = r.content.jsonString
        usage = r.usage
      } catch where textFallback && ["refusal", "guardrail_violation"].contains(errorKind(error)) {
        // guided generation is refused far more often than plain text on medical topics: ask again for plain text
        // with the schema in the instructions (the engine extracts and coerces the JSON)
        stats.bump("fallback_text")
        let s2 = LanguageModelSession(model: fallbackModel, instructions: system +
          "\n\nAnswer with one JSON object only, matching this JSON schema:\n" + raw.jsonString)
        let r = try await s2.respond(to: user, options: opts)
        content = r.content
        usage = r.usage
        stats.bump("fallback_ok")
      }
    } else {
      let r = try await session.respond(to: user, options: opts)
      content = r.content
      usage = r.usage
    }
    let dt = Date().timeIntervalSince(t0)
    stats.gen(dt, usage.input.totalTokenCount, usage.output.totalTokenCount)
    stats.bump("ok")
    let finish = (maxTokens != nil && usage.output.totalTokenCount >= maxTokens!) ? "length" : "stop"
    if finish == "length" { stats.bump("length") }
    return (200, ["id": UUID().uuidString, "object": "chat.completion", "model": "apple-fm",
                  "choices": [["index": 0, "message": ["role": "assistant", "content": content], "finish_reason": finish]],
                  "usage": ["prompt_tokens": usage.input.totalTokenCount, "completion_tokens": usage.output.totalTokenCount,
                            "total_tokens": usage.totalTokenCount]])
  } catch {
    let kind = errorKind(error)
    stats.bump("err_" + kind)
    // the engine's client treats "schema"/"grammar" in a 400 as "no structured output": keep those words out
    let msg = "\(kind): \(error)".replacingOccurrences(of: "schema", with: "sch.", options: .caseInsensitive)
      .replacingOccurrences(of: "grammar", with: "gr.", options: .caseInsensitive)
    FileHandle.standardError.write("[\(kind)] \(String(describing: error).prefix(300))\n".data(using: .utf8)!)
    return (400, ["error": ["message": String(msg.prefix(600)), "type": kind]])
  }
}

// ---- embeddings ----------------------------------------------------------------------------------------------
final class Embedder: @unchecked Sendable {
  let lock = NSLock()
  let model: NLContextualEmbedding?
  init() {
    model = NLContextualEmbedding(language: .english)  // one multilingual model serves all Latin-script languages
    try? model?.load()
  }
  var info: [String: Any] {
    guard let m = model else { return [:] }
    return ["model_identifier": m.modelIdentifier, "dimension": m.dimension, "revision": m.revision,
            "max_sequence_length": m.maximumSequenceLength]
  }
  let sentence = NLEmbedding.sentenceEmbedding(for: .english)
  func embed(_ text: String, sentenceModel: Bool = false) throws -> [Float] {
    if sentenceModel {
      guard let v = sentence?.vector(for: text) else { throw SchemaError(description: "no sentence vector") }
      stats.bump("embed_texts")
      return v.map { Float($0) }
    }
    guard let m = model else { throw SchemaError(description: "no contextual embedding model") }
    let rec = NLLanguageRecognizer(); rec.processString(text)
    lock.lock(); defer { lock.unlock() }
    let res = try m.embeddingResult(for: text, language: rec.dominantLanguage)
    var sum = [Double](repeating: 0, count: m.dimension); var n = 0
    res.enumerateTokenVectors(in: text.startIndex..<text.endIndex) { v, _ in
      for i in 0..<min(v.count, sum.count) { sum[i] += v[i] }
      n += 1
      return true
    }
    stats.bump("embed_texts")
    return sum.map { Float($0 / Double(max(n, 1))) }
  }
}
let embedder = Embedder()

func embeddings(_ body: GeneratedContent) -> (Int, [String: Any]) {
  var inputs: [String] = []
  if let a = body["input"]?.arr { inputs = a.compactMap { $0.str } } else if let s = body["input"]?.str { inputs = [s] }
  do {
    let sm = body["model"]?.str == "apple-nlsentence"
    let data = try inputs.enumerated().map { i, t in ["object": "embedding", "index": i, "embedding": try embedder.embed(t, sentenceModel: sm)] as [String: Any] }
    return (200, ["object": "list", "model": "apple-nlembed", "data": data])
  } catch {
    stats.bump("err_embed")
    return (500, ["error": ["message": "\(error)"]])
  }
}

func models() -> [String: Any] {
  ["object": "list", "data": [
    ["id": "apple-fm", "object": "model", "owned_by": "apple",
     "meta": ["os_build": osBuild, "os_version": osVersion, "context_size": chatModel.contextSize,
              "guardrails": permissive ? "permissive" : "default", "text_fallback": textFallback, "available": "\(chatModel.availability)"]],
    ["id": "apple-nlembed", "object": "model", "owned_by": "apple", "meta": embedder.info.merging(["os_build": osBuild]) { a, _ in a }],
    ["id": "apple-nlsentence", "object": "model", "owned_by": "apple", "meta": ["dimension": embedder.sentence?.dimension ?? 0, "revision": embedder.sentence?.revision ?? 0, "os_build": osBuild]],
  ]]
}

// ---- minimal HTTP/1.1 ----------------------------------------------------------------------------------------
func respond(_ conn: NWConnection, _ status: Int, _ obj: Any) {
  let body = (try? JSONSerialization.data(withJSONObject: obj)) ?? Data()
  var head = "HTTP/1.1 \(status) \(status == 200 ? "OK" : "Error")\r\nContent-Type: application/json\r\n"
  head += "Content-Length: \(body.count)\r\nConnection: close\r\n\r\n"
  conn.send(content: head.data(using: .utf8)! + body, completion: .contentProcessed { _ in conn.cancel() })
}

func handle(_ conn: NWConnection, _ method: String, _ path: String, _ body: Data) {
  let p = path.split(separator: "?").first.map(String.init) ?? path
  switch (method, p) {
  case ("GET", "/health"): respond(conn, 200, ["status": "ok"])
  case ("GET", "/v1/models"): respond(conn, 200, models())
  case ("GET", "/stats"): respond(conn, 200, stats.json())
  case ("POST", "/v1/chat/completions"), ("POST", "/v1/embeddings"):
    guard let s = String(data: body, encoding: .utf8), let js = try? GeneratedContent(json: s) else {
      respond(conn, 400, ["error": ["message": "bad json"]]); return
    }
    if p.hasSuffix("embeddings") {
      DispatchQueue.global().async { let (c, o) = embeddings(js); respond(conn, c, o) }
    } else {
      Task { let (c, o) = await chat(js); respond(conn, c, o) }
    }
  default: respond(conn, 404, ["error": ["message": "not found"]])
  }
}

func receive(_ conn: NWConnection, _ buf: Data) {
  conn.receive(minimumIncompleteLength: 1, maximumLength: 1 << 20) { data, _, done, err in
    var buf = buf
    if let d = data { buf.append(d) }
    if let r = buf.range(of: Data("\r\n\r\n".utf8)) {
      let head = String(data: buf[..<r.lowerBound], encoding: .utf8) ?? ""
      let lines = head.components(separatedBy: "\r\n")
      let parts = lines.first?.split(separator: " ") ?? []
      let len = lines.compactMap { l -> Int? in
        let kv = l.split(separator: ":", maxSplits: 1)
        return kv.count == 2 && kv[0].lowercased() == "content-length" ? Int(kv[1].trimmingCharacters(in: .whitespaces)) : nil
      }.first ?? 0
      let body = buf[r.upperBound...]
      if body.count >= len, parts.count >= 2 {
        handle(conn, String(parts[0]), String(parts[1]), Data(body.prefix(len)))
        return
      }
    }
    if done || err != nil { conn.cancel(); return }
    receive(conn, buf)
  }
}

@main struct Server {
  static func main() {
    let params = NWParameters.tcp
    params.requiredLocalEndpoint = NWEndpoint.hostPort(host: "127.0.0.1", port: NWEndpoint.Port(rawValue: port)!)
    let listener = try! NWListener(using: params)
    listener.newConnectionHandler = { c in
      c.start(queue: .global())
      receive(c, Data())
    }
    listener.stateUpdateHandler = { s in
      if case .ready = s { print("afm-server ready on 127.0.0.1:\(port) (\(osBuild), guardrails \(permissive ? "permissive" : "default"), ctx \(chatModel.contextSize), \(chatModel.availability))"); fflush(stdout) }
      if case let .failed(e) = s { print("listener failed: \(e)"); exit(1) }
    }
    listener.start(queue: .global())
    dispatchMain()
  }
}
