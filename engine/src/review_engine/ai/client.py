"""Client for the user's own OpenAI-compatible LLM server, with a deterministic on-disk cache.

Determinism contract (DESIGN §6): temperature 0 + fixed seed, and every response is cached under
sha256(model id + model fingerprint + task id/version + full request). A re-run with the same model and
the same input replays the cached answers, so results are reproducible even if the server is not.
Every call is recorded in an audit trail that goes into run.json.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

import httpx
import numpy as np

from ..config import LLMConfig


class LLMError(RuntimeError):
    pass


# Opt-in record of every answered call (prompt, schema, parsed answer), used to build training data for a small
# model from a larger "teacher" (DESIGN §17g). Off unless ONYOURBOX_REVIEW_CAPTURE names a .jsonl file; it does not
# touch the cache key. ONYOURBOX_REVIEW_CAPTURE_TAG labels the lines (e.g. the paper id).
_CAPTURE_LOCK = threading.Lock()


def _capture(record: dict) -> None:
    path = (os.environ.get("ONYOURBOX_REVIEW_CAPTURE") or os.environ.get("TANDEM_REVIEW_CAPTURE"))
    if not path:
        return
    record = {"tag": os.environ.get("ONYOURBOX_REVIEW_CAPTURE_TAG", os.environ.get("TANDEM_REVIEW_CAPTURE_TAG", "")), **record}
    line = json.dumps(record, ensure_ascii=False)
    with _CAPTURE_LOCK, open(path, "a", encoding="utf-8") as f:
        f.write(line + "\n")


@dataclass
class CallRecord:
    task: str
    version: str
    key: str
    cached: bool
    seconds: float
    ok: bool
    error: str | None = None
    prompt_chars: int = 0
    prompt_tokens: int = 0
    output_tokens: int = 0


@dataclass
class LLMClient:
    cfg: LLMConfig
    cache_path: Path
    calls: list[CallRecord] = field(default_factory=list)
    use_cache: bool = True  # False: always ask the server (answers are still stored)

    def __post_init__(self):
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.cache_path, check_same_thread=False)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("CREATE TABLE IF NOT EXISTS chat (key TEXT PRIMARY KEY, t REAL, task TEXT, response TEXT)")
        self._db.execute("CREATE TABLE IF NOT EXISTS embed (key TEXT PRIMARY KEY, dim INTEGER, vec BLOB)")
        self._db.execute("CREATE TABLE IF NOT EXISTS model (id TEXT PRIMARY KEY, base TEXT, fp TEXT, info TEXT)")
        self._lock = threading.Lock()
        self._http = httpx.Client(base_url=self.cfg.base_url.rstrip("/") + "/", timeout=self.cfg.timeout,
                                  headers={"Authorization": f"Bearer {self.cfg.api_key}"})
        self._ehttp = (httpx.Client(base_url=self.cfg.embed_base_url.rstrip("/") + "/", timeout=self.cfg.timeout,
                                    headers={"Authorization": f"Bearer {self.cfg.api_key}"})
                       if self.cfg.embed_base_url else self._http)
        self._schema_ok: bool | None = None  # does the server accept response_format json_schema?
        self._no_think_ok = True  # does the server accept reasoning_effort="none"?
        self._fp: dict[str, str] = {}

    def close(self):
        self._http.close()
        if self._ehttp is not self._http:
            self._ehttp.close()
        self._db.close()

    # ---- model identity -------------------------------------------------------------------------
    def models(self) -> list[str]:
        r = self._http.get("models")
        r.raise_for_status()
        return [m["id"] for m in r.json().get("data", [])]

    def _base(self, model: str) -> str:
        return self.cfg.embed_base_url if (model == self.cfg.embed_model and self.cfg.embed_base_url) else self.cfg.base_url

    def model_info(self, model: str) -> dict | None:
        """What the server tells about the model (quantization, arch...), or None if it cannot be read."""
        root = self._base(model).rstrip("/").removesuffix("/v1")
        try:  # LM Studio's richer endpoint
            r = self._http.get(f"{root}/api/v0/models/{model}")
            if r.status_code == 200:
                d = r.json()
                return {"id": model, **{k: d.get(k) for k in ("arch", "quantization", "compatibility_type", "publisher",
                                                               "type", "max_context_length", "loaded_context_length")}}
        except (httpx.HTTPError, ValueError):
            pass
        try:  # Ollama
            r = self._http.post(f"{root}/api/show", json={"model": model})
            if r.status_code == 200:
                d = r.json()
                det = d.get("details", {}) or {}
                return {"id": model, "digest": hashlib.sha256(json.dumps(det, sort_keys=True).encode()).hexdigest(),
                        **{k: v for k, v in det.items() if isinstance(v, str)}}
        except (httpx.HTTPError, ValueError):
            pass
        try:  # any OpenAI-compatible server: the model must at least be listed
            r = self._http.get(f"{root}/v1/models")
            entry = next((m for m in r.json().get("data", []) if m.get("id") == model), None) if r.status_code == 200 else None
            if entry is not None:
                # what the listing says about the weights (llama.cpp: "meta" with size / parameter count; vLLM: "root"
                # path): two different models served under the same name must not share cached answers
                info = {"id": model, "listed_only": True,
                        **{k: entry[k] for k in ("meta", "root", "owned_by") if entry.get(k) is not None}}
                if isinstance(info.get("meta"), dict):  # the loaded context size is a setting, not the model
                    info["meta"] = {k: v for k, v in info["meta"].items() if k != "n_ctx"}
                try:  # llama.cpp names the loaded file
                    pr = self._http.get(f"{root}/props")
                    if pr.status_code == 200 and pr.json().get("model_path"):
                        info["model_file"] = Path(pr.json()["model_path"]).name
                except (httpx.HTTPError, ValueError):
                    pass
                return info
        except (httpx.HTTPError, ValueError):
            pass
        return None

    def fingerprint(self, model: str) -> str:
        """Stable identity of the model for the cache key. If the server cannot be asked right now, the last
        fingerprint recorded for this model and server is reused (never a weaker substitute)."""
        if model in self._fp:
            return self._fp[model]
        base = self._base(model)
        info = self.model_info(model)
        if info is not None:
            info.pop("loaded_context_length", None)
            fp = hashlib.sha256(json.dumps(info, sort_keys=True).encode()).hexdigest()[:16]
            self._put("INSERT OR REPLACE INTO model VALUES (?,?,?,?)", (model, base, fp, json.dumps(info)))
        else:
            with self._lock:
                row = self._db.execute("SELECT fp FROM model WHERE id=? AND base=?", (model, base)).fetchone()
            if not row:
                raise LLMError(f"cannot read model information for {model!r} from {base}")
            fp = row[0]
        self._fp[model] = fp
        return fp

    # ---- cache ----------------------------------------------------------------------------------
    def _get(self, table: str, key: str):
        with self._lock:
            return self._db.execute(f"SELECT * FROM {table} WHERE key=?", (key,)).fetchone()

    def _put(self, sql: str, args: tuple):
        with self._lock:
            self._db.execute(sql, args)
            self._db.commit()

    # ---- chat -----------------------------------------------------------------------------------
    def chat_json(self, task: str, version: str, system: str, user: str, schema: dict,
                  max_tokens: int = 1024) -> dict:
        """One structured call. Returns the parsed JSON object (validated against nothing but JSON shape;
        callers verify content). Raises LLMError when the model gives no usable JSON."""
        model = self.cfg.model
        request = {
            "model": model, "temperature": self.cfg.temperature, "seed": self.cfg.seed, "max_tokens": max_tokens,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        }
        try:
            fp = self.fingerprint(model)
        except LLMError:
            raise
        except Exception as e:  # noqa: BLE001
            raise LLMError(f"model fingerprint: {e}") from e
        # max_tokens is a budget, not part of the question: tuning it must not invalidate cached answers
        ident = {k: v for k, v in request.items() if k != "max_tokens"}
        key = hashlib.sha256(json.dumps({"fp": fp, "task": task, "version": version,
                                         "request": ident, "schema": schema}, sort_keys=True).encode()).hexdigest()
        row = self._get("chat", key) if self.use_cache else None
        capture = {"task": task, "version": version, "key": key[:16], "model": model, "fp": fp, "system": system,
                   "user": user, "schema": schema, "max_tokens": max_tokens}
        if row:
            self.calls.append(CallRecord(task, version, key[:16], True, 0.0, True, prompt_chars=len(system) + len(user)))
            data = json.loads(row[3])
            _capture({**capture, "cached": True, "structured": None, "response": data})
            return data

        t0 = time.time()
        usage: dict = {}
        try:
            text, usage, finish = self._complete(request, schema)
            if finish == "length" and _degenerate(text):
                # the model got stuck repeating a token: the same seed would repeat it, so retry once with another
                # seed (the answer is cached under the original key, so later runs stay identical)
                text, usage, finish = self._complete(dict(request, seed=(self.cfg.seed or 0) + 1), schema)
            if finish == "length":  # sporadic (batched decoding is not bit-exact): one retry with more room
                text, usage, finish = self._complete(dict(request, max_tokens=int(max_tokens * 1.5)), schema)
            if finish == "length":
                raise LLMError(f"answer cut off at max_tokens={max_tokens}: …{text[-160:]!r}")
            data = parse_json(text)
        except Exception as e:  # noqa: BLE001 - recorded in the audit trail, raised to the caller
            self.calls.append(CallRecord(task, version, key[:16], False, round(time.time() - t0, 2), False,
                                         error=str(e)[:300], prompt_chars=len(system) + len(user),
                                         prompt_tokens=usage.get("prompt_tokens") or 0,
                                         output_tokens=usage.get("completion_tokens") or 0))
            raise LLMError(f"{task}: {e}") from e
        self._put("INSERT OR REPLACE INTO chat VALUES (?,?,?,?)", (key, time.time(), task, json.dumps(data)))
        _capture({**capture, "cached": False, "structured": self._schema_ok is not False, "response": data,
                  "usage": {k: usage.get(k) for k in ("prompt_tokens", "completion_tokens")}})
        self.calls.append(CallRecord(task, version, key[:16], False, round(time.time() - t0, 2), True,
                                     prompt_chars=len(system) + len(user),
                                     prompt_tokens=usage.get("prompt_tokens") or 0,
                                     output_tokens=usage.get("completion_tokens") or 0))
        return data

    def _body(self, request: dict, schema: dict, structured: bool) -> dict:
        body = dict(request)
        if self._no_think_ok:
            # reasoning models (Qwen 3.x, gpt-oss…) would otherwise "think" for hundreds of tokens before each short
            # JSON answer; the checks are narrow enough that thinking adds time, not accuracy. Not part of the cache key.
            body["reasoning_effort"] = "none"
        if structured:
            body["response_format"] = {"type": "json_schema",
                                       "json_schema": {"name": "result", "strict": True, "schema": schema}}
        else:  # server without structured output: instructions + JSON extraction
            msgs = [dict(m) for m in body["messages"]]
            msgs[0]["content"] += "\n\nAnswer with one JSON object only, matching this JSON schema:\n" + json.dumps(schema)
            body["messages"] = msgs
        return body

    def _complete(self, request: dict, schema: dict) -> tuple[str, dict, str | None]:
        structured = self._schema_ok is not False
        body = self._body(request, schema, structured)
        for attempt in range(3):
            try:
                r = self._http.post("chat/completions", json=body)
            except httpx.TransportError:
                if attempt == 2:
                    raise
                time.sleep(2 * (attempt + 1))
                continue
            if r.status_code in (400, 422):
                err = r.text[:500]
                if self._no_think_ok and re.search(r"reasoning", err, re.I):
                    self._no_think_ok = False  # the server does not know the option: ask without it
                    body = self._body(request, schema, structured)
                    continue
                if structured and re.search(r"response_format|json_schema|schema|grammar", err, re.I):
                    # the server does not support structured output (a property of the server, not the request)
                    self._schema_ok = False
                    structured = False
                    body = self._body(request, schema, False)
                    continue
                raise LLMError(f"server rejected the request ({r.status_code}): {err}")
            if r.status_code >= 500 and attempt < 2:
                time.sleep(2 * (attempt + 1))
                continue
            r.raise_for_status()
            if structured:
                self._schema_ok = True
            js = r.json()
            ch = js["choices"][0]
            return ch["message"].get("content") or "", js.get("usage") or {}, ch.get("finish_reason")
        raise LLMError("no response")

    # ---- embeddings -----------------------------------------------------------------------------
    def embed(self, texts: list[str], batch: int = 32) -> np.ndarray:
        """L2-normalised embeddings, cached per text."""
        model = self.cfg.embed_model
        if not model:
            raise LLMError("no embedding model configured")
        fp = self.fingerprint(model)
        keys = [hashlib.sha256(f"{fp}|{model}|{t}".encode()).hexdigest() for t in texts]
        out: list[np.ndarray | None] = [None] * len(texts)
        todo = []
        for i, k in enumerate(keys):
            row = self._get("embed", k)
            if row:
                out[i] = np.frombuffer(row[2], dtype=np.float32)
            else:
                todo.append(i)
        for s in range(0, len(todo), batch):
            idx = todo[s:s + batch]
            data = self._embed_batch(model, [texts[i] for i in idx])
            for i, d in zip(idx, data):
                v = np.asarray(d["embedding"], dtype=np.float32)
                v /= (np.linalg.norm(v) or 1.0)
                out[i] = v
            with self._lock:  # one commit per batch, not per vector
                self._db.executemany("INSERT OR REPLACE INTO embed VALUES (?,?,?)",
                                     [(keys[i], len(out[i]), out[i].tobytes()) for i in idx])
                self._db.commit()
        if not texts:
            return np.zeros((0, 0), dtype=np.float32)
        return np.vstack(out)

    def _embed_batch(self, model: str, inputs: list[str]) -> list[dict]:
        last: Exception | None = None
        for attempt in range(3):
            try:
                r = self._ehttp.post("embeddings", json={"model": model, "input": inputs})
                if r.status_code >= 500:
                    raise httpx.HTTPStatusError("server error", request=r.request, response=r)
                r.raise_for_status()
                data = sorted(r.json()["data"], key=lambda d: d["index"])
                if len(data) != len(inputs):
                    raise ValueError(f"{len(data)} embeddings for {len(inputs)} inputs")
                return data
            except (httpx.HTTPError, ValueError, KeyError) as e:
                last = e
                time.sleep(2 * (attempt + 1))
        raise LLMError(f"embeddings failed: {last}")

    def _fp_or_none(self, model: str) -> str | None:
        try:
            return self.fingerprint(model) if model else None
        except LLMError:
            return None

    def audit(self) -> dict:
        n = len(self.calls)
        return {
            "model": self.cfg.model, "model_fingerprint": self._fp_or_none(self.cfg.model),
            "embed_model": self.cfg.embed_model or None,
            "embed_fingerprint": self._fp_or_none(self.cfg.embed_model),
            "tier": self.cfg.tier, "temperature": self.cfg.temperature, "seed": self.cfg.seed,
            "calls": n, "cached": sum(c.cached for c in self.calls), "failed": sum(not c.ok for c in self.calls),
            "seconds": round(sum(c.seconds for c in self.calls), 1),
            "by_task": _by_task(self.calls),
            "log": [asdict(c) for c in self.calls],
        }


def _by_task(calls: list[CallRecord]) -> dict:
    out: dict[str, dict] = {}
    for c in calls:
        d = out.setdefault(c.task, {"calls": 0, "cached": 0, "failed": 0, "seconds": 0.0, "output_tokens": 0})
        d["calls"] += 1
        d["seconds"] = round(d["seconds"] + c.seconds, 1)
        d["output_tokens"] += c.output_tokens
        d["cached"] += c.cached
        d["failed"] += not c.ok
    return out


_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.S)


_BAD_ESCAPE = re.compile(r"\\(?![\"\\/bfnrt]|u[0-9a-fA-F]{4})")


def _degenerate(text: str) -> bool:
    """A run of one repeated character or control characters at the end of a cut-off answer."""
    tail = text[-200:]
    return bool(re.search(r"(.)\1{40,}", tail) or sum(c < " " and c not in "\n\t\r" for c in tail) > 20)


def parse_json(text: str) -> dict:
    """Parse a JSON object from a model reply (tolerates code fences, thinking preambles, trailing text,
    and invalid backslash escapes such as ``\\u`` without four hex digits)."""
    try:
        return _parse_json(text)
    except ValueError:
        return _parse_json(_BAD_ESCAPE.sub(r"\\\\", text))


def _parse_json(text: str) -> dict:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    m = _FENCE.search(text)
    if m:
        text = m.group(1)
    try:
        v = json.loads(text)
        if isinstance(v, dict):
            return v
    except json.JSONDecodeError:
        pass
    start = text.find("{")
    if start < 0:
        raise ValueError("no JSON object in the reply")
    obj, _ = json.JSONDecoder().raw_decode(text[start:])
    if not isinstance(obj, dict):
        raise ValueError("reply is not a JSON object")
    return obj
