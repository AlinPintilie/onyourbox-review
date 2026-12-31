# Design — OnYourBox Paper Review, local paper review & plagiarism checker

> OnYourBox Paper Review (`onyourbox-review`). Status: **v0.2**, 2026-11-30 — M1 implemented.
> This document records the decisions agreed so far. Change it before changing the code.

## 1. What it is

A desktop application that reviews scientific papers, theses and reports **entirely on the user's
machine**, using a local LLM the user connects (Ollama, LM Studio, llama.cpp, vLLM — any
OpenAI-compatible endpoint).

It combines:

1. **Deterministic checks**, like classic plagiarism software: text similarity against sources,
   citation/bibliography consistency, quote verification, number consistency.
2. **AI analysis on top of deterministic flags**: triage of matches, paraphrase and translation
   detection, and the core innovation — **checking that each cited claim is actually supported by
   the cited source**, using the source PDFs the user provides.
3. **An editorial review**: language, clarity, structure, terminology — what a human reviewer does.

Output: an HTML report (similarity-report style, with highlighted sources) **and** the original document
annotated with reviewer comments (DOCX in → DOCX with comments; PDF in → annotated PDF).

## 2. Principles

| Principle | Meaning |
| --- | --- |
| **Evidence first** | Every finding points to an exact span in the paper and, when relevant, an exact span in a source. No finding without a location. |
| **Deterministic first** | Everything that can be computed without an LLM is. The LLM judges flags and passages; it never searches the whole document freely. |
| **Verifiable AI** | Any text the LLM quotes (evidence, problematic span) must be found verbatim in the paper or source, or the finding is discarded/retried. This is our main anti-hallucination guard. |
| **Local first** | Nothing leaves the machine unless the user opts into a privacy level that allows it (§5). |
| **Honest limits** | The report states what was compared against and what was not (e.g. "no web-scale database"). |
| **Configurable** | Language, prompts, thresholds, profiles and model tiers are config files, overridable by the user. |
| **Small-model friendly** | AI tasks are narrow, with constrained JSON output, so 4–8B models are useful on <16 GB RAM machines. |

## 3. Non-goals (v1)

- AI-generated-text detection (unreliable, causes false accusations).
- Web-scale plagiarism database (we compare only against provided sources, prior works and optional OA fetches).
- PRISMA / systematic-review compliance (v1 profile is the **narrative** review).
- Predatory-journal and outdated-guideline checks (later).
- LaTeX input (later; DOCX and PDF only).
- Free-form "is this medically true" judgements from the model's own knowledge (§7.3).

## 4. Architecture

```
                  ┌──────────────────────────────────────────────┐
 paper.docx/pdf ─►│ L0  Ingest & structure                       │
 sources/*.pdf  ─►│     text + offsets, sections, paragraphs,     │
 prior works    ─►│     in-text citations, bibliography, tables   │
                  └───────────────┬──────────────────────────────┘
                                  ▼
                  ┌──────────────────────────────────────────────┐
                  │ L1  Deterministic checks  → FLAGS            │
                  │  • fingerprint similarity (winnowing) + exact │
                  │    alignment vs sources / prior works         │
                  │  • citation ↔ bibliography consistency        │
                  │  • quoted text ↔ source verbatim              │
                  │  • numbers: internal consistency, extraction  │
                  │  • references: DOI/metadata, retractions (P1) │
                  │  • style/format rules from the profile        │
                  └───────────────┬──────────────────────────────┘
                                  ▼
                  ┌──────────────────────────────────────────────┐
                  │ L2  AI triage of flags                        │
                  │  match → properly cited / needs quotes /      │
                  │  missing citation / common phrase             │
                  └───────────────┬──────────────────────────────┘
                                  ▼
                  ┌──────────────────────────────────────────────┐
                  │ L3  AI chunk analysis (section-aware)         │
                  │  • claim extraction                           │
                  │  • claim ↔ cited source support (retrieval)   │
                  │  • numbers from studies vs source             │
                  │  • paraphrase & cross-lingual candidates      │
                  │  • uncited claims, logic gaps, contradictions │
                  └───────────────┬──────────────────────────────┘
                                  ▼
                  ┌──────────────────────────────────────────────┐
                  │ L4  Editorial review                          │
                  │  language, clarity, terminology, structure,   │
                  │  final reviewer report (synthesised from      │
                  │  findings, not from raw text)                 │
                  └───────────────┬──────────────────────────────┘
                                  ▼
                     HTML report  +  annotated DOCX / PDF
```

### 4.1 L0 — Ingest & structure

- **DOCX**: `python-docx` — headings, paragraphs, footnotes, tables, existing comments. Offsets are
  kept per run so comments can be anchored back precisely.
- **PDF**: `pypdfium2` for text with page coordinates (needed for annotation output), layout
  heuristics for columns, headers/footers, hyphenation. `docling` is an optional heavy extra
  (pulls PyTorch) for hard layouts; not in the default install.
- **Canonical document model**: `Document → Section → Paragraph → Sentence`, each with a stable id,
  character offsets into a normalised text, and a back-mapping to the original (DOCX run / PDF page+bbox).
- **Citations in text**: regex families for author–year (APA/Harvard/Vancouver variants) and numeric
  (`[1]`, `[1–3]`, superscripts in DOCX). Style is auto-detected, overridable by the profile.
- **Bibliography parsing**: heuristics first; LLM fallback with a strict JSON schema for entries the
  heuristics can't parse; at privacy level ≥1, normalise via Crossref/OpenAlex.
- **Source matching**: each PDF in the sources folder is matched to a bibliography entry by DOI
  (extracted from the PDF), then by fuzzy title/author/year. The app reports: matched, unmatched
  PDFs, references without a PDF, and (privacy ≥1) which missing ones are available open access.

### 4.2 L1 — Deterministic checks

**Similarity (plagiarism).**
- Normalisation: Unicode NFKC, case folding, diacritics folded for matching (kept for display),
  punctuation stripped, stemming with Snowball using the language of each source index.
- Candidate detection: **winnowing** over word k-grams (default k=5, window w=4) — the MOSS approach;
  fingerprints of every indexed source are stored once in the source library. One shared fingerprint
  qualifies a candidate for token verification. A separate exact pass checks paragraph boundaries
  within a section, requiring at least four words on each side.
- Exact alignment: candidate regions are extended/aligned (`rapidfuzz`) to produce exact spans on
  both sides with a similarity ratio. See [evaluation and limitations](docs/similarity-plan.md).
- Classification: `identical` (≥0.95), `near-identical` (≥0.80) — both count in the score.
- Exclusions (all configurable): bibliography section, text in quotes **with** an attached citation,
  matches shorter than **8 words**, user-defined boilerplate (e.g. ethics statements).
- Self-plagiarism: the user's prior works are a separate corpus with its own score.

**Citations & references.**
- Every in-text citation resolves to a bibliography entry and vice versa (orphans both ways).
- Numbering order (numeric styles), duplicates, consistency of formatting against the profile style.
- DOI validity and metadata agreement (privacy ≥1): title/year/authors in the bibliography match Crossref.
- **Retractions** (privacy ≥1): Crossref metadata includes Retraction Watch data; retracted, corrected or
  "expression of concern" works are flagged `critical`/`major`.

**Quotes.** Text in quotation marks with a citation must appear (near-)verbatim in the cited source
when that source PDF is present.

**Numbers.** Extract numeric expressions with units/context (percentages, CIs, p-values, sample sizes,
HR/OR/RR). Check internal consistency (same quantity reported differently across sections,
abstract vs body). These extractions also feed L3 numeric verification against sources.

**Profile rules.** Required sections, word limits, heading structure, reference style — declarative
rules in the profile YAML.

### 4.3 L2 — AI triage

Each similarity flag is sent with the paper span, the source span and surrounding context.
The model returns `{verdict, rationale}` with verdict in
`properly_cited | needs_quotation_marks | missing_citation | common_phrase | uncertain`.
Triage never removes a flag from the similarity score; it changes severity and explanation.

### 4.4 L3 — AI chunk analysis

**Chunking.** Section-aware: paragraphs grouped up to a token budget set by the model tier, never
crossing section boundaries, with one sentence of overlap. Each chunk is prefixed with a compact
**document card** (~400 tokens: title, abstract summary, outline, key terms) so small models keep context.

**Tasks** (each a separate, narrow prompt with a JSON schema):

| Task | Input | Output |
| --- | --- | --- |
| `extract_claims` | chunk | claims with their citation markers and spans |
| `claim_support` | claim + top-k passages retrieved from the **cited** source | `supported / partially / unsupported / contradicted / not_found` + verbatim evidence quote |
| `numeric_support` | claim with numbers + source passages | match / mismatch / not found, with the source number |
| `uncited_claims` | chunk | factual claims that need a citation but have none |
| `paraphrase_check` | paper span + candidate source span (embedding match, any language) | close paraphrase / translation / independent |
| `consistency` | claim pairs with overlapping entities/numbers across sections | contradiction or not |

**Retrieval** for `claim_support`: hybrid BM25 + embeddings over the cited source's chunks only;
falls back to the whole library to suggest "this claim is actually supported by source Y" (a
mis-citation).

**Cross-lingual / paraphrase candidates**: multilingual embeddings (e.g. `bge-m3` served by the local
LLM server) at sentence/paragraph level against all indexed sources; high-similarity pairs not
already caught by L1 go to `paraphrase_check`. These are reported **separately** from the similarity %.

### 4.5 L4 — Editorial review

- Per paragraph: grammar, spelling, word choice, clarity, sentence length, hedging, register,
  terminology/abbreviation consistency (abbreviation defined before use, used consistently).
  Each issue quotes the exact span (verified) and proposes a fix.
- Optional LanguageTool integration if the user runs a LanguageTool server (LGPL, Java — not bundled).
- Section level (medium/large tiers only): structure, flow, balance of the narrative review,
  stated limitations, scope vs conclusions.
- **Final reviewer report**: synthesised from the collected findings — summary, strengths, major
  issues, minor issues, editorial issues. A final recommendation (accept / minor / major / reject)
  exists but is **off by default**.

## 5. Privacy levels

| Level | What leaves the machine | What we gain | Default |
| --- | --- | --- | --- |
| **0 — Offline** | nothing | local sources only | |
| **1 — Bibliography only** | DOIs/titles from the reference list (already public) | metadata validation, retraction checks, OA full text (Unpaywall, Europe PMC, PMC, PubMed) | **✔** |
| **2 — Europe PMC search** | manually entered keywords or DOI | additional open-access articles | explicit opt-in per run |

The report header always states the level used. Network calls go through one module with a log the
user can inspect. No telemetry.

## 6. Determinism contract

- Same input + same config + same model ⇒ **identical report**.
- LLM calls: temperature 0, fixed seed, JSON-schema-constrained output where the server supports it.
- Every LLM call is cached in the project DB, keyed by
  `sha256(model id + model digest + prompt template id/version + rendered prompt + params)`.
  Re-runs are served from cache; `--no-cache` forces recomputation.
- Every AI finding keeps an **audit trail**: template, rendered prompt, raw response, model, evidence spans.
- Each report embeds a **run manifest**: app version, config hash, model(s) and digests, privacy level,
  corpus list with file hashes.
- Deterministic and AI findings carry distinct badges in the UI and report.

## 7. Models

### 7.1 Connection

By default the app runs its own models (§17d): llama.cpp's `llama-server`, bundled with the app, serves
bge-m3 and a chat model chosen for the computer's memory, only while a review runs. A user's own server
stays possible. Either way the engine talks to the models through one OpenAI-compatible client (`/v1/chat/completions`, `/v1/embeddings`, `/v1/models`). The user sets
base URL, API key (optional), chat model and embedding model. Cloud endpoints work through the same
interface, but they are the user's explicit choice and are shown as such in the report.

### 7.2 Tiers

| Tier | Typical size | RAM (Q4, incl. embeddings) | Used for |
| --- | --- | --- | --- |
| **small** | 3–8B | < 16 GB machine | L2 triage, claim support, numeric support, paragraph-level editorial |
| **medium** | 12–14B | ~16–24 GB | + uncited claims, consistency, better editorial |
| **large** | 27–32B | 32 GB+ | + section-level critique, final report synthesis |

The tier sets chunk size, number of retrieved passages, which tasks run and which prompt variants
are used. Tier is auto-suggested from the model's parameter count, overridable.

### 7.3 Factual correctness (scope)

"Correctness" means, in order of trust:
1. consistency with the **provided sources** (claim support, numeric support, quotes);
2. **internal** consistency of the paper;
3. model opinion — shown only as low-confidence observations, never as errors, clearly labelled.

## 8. Profiles

A profile is a YAML file that selects checks, rules, prompt variants and severities.

- `generic` — any paper.
- `medical-narrative-review` (v1 target) — adds:
  - retraction checks as `critical` (privacy ≥1);
  - **numeric claims from studies verified against the source** (effect sizes, percentages, CIs, n);
  - narrative-review structure expectations (scope/objective, search approach described,
    limitations, conclusions supported by the reviewed literature);
  - Vancouver/AMA/APA reference style rules (detected).

Later: systematic review (PRISMA 2020), original research (statcheck-style p-value recomputation,
GRIM), thesis profiles per university.

## 9. Configuration & languages

- UI is English, with i18n files (`locales/<lang>.json`).
- Paper language is detected per document (and per paragraph for mixed text); it selects
  stemmer, citation patterns and the **prompt set**.
- Prompts are Jinja2 templates in `prompts/<lang>/<task>.yaml` with an id and version. Missing
  languages fall back to `en` prompts with an instruction to answer in the paper's language.
- Users can override any prompt, threshold or profile from a user config directory; overrides are
  part of the config hash in the run manifest.

## 10. Data & storage

- Everything local. One **SQLite** database per project (document model, findings, LLM cache, audit trail).
- A shared **source library** (SQLite + files): each source PDF is parsed, fingerprinted and embedded
  **once** and reused across projects. Keyed by file hash; DOI when known.
- Vectors: brute-force NumPy search is enough for the expected scale (thousands of chunks);
  `sqlite-vec` if needed later.

### 10.1 Finding model

```text
Finding
  id, run_id
  layer        L1 | L2 | L3 | L4
  kind         similarity | citation_orphan | quote_mismatch | claim_unsupported | number_mismatch | retraction | editorial | ...
  origin       deterministic | ai
  severity     critical | major | minor | suggestion
  confidence   0..1   (1.0 for deterministic)
  location     paragraph id, char span, original mapping (docx run / pdf page+bbox)
  evidence[]   source id, page, char span, verbatim text
  message, suggestion
  audit_ref    → LLM call record (AI findings)
```

## 11. Scoring

- **Similarity %** = words in the paper body covered by `identical`/`near-identical` matches after
  exclusions ÷ body words. Shown overall and per source.
- **Self-similarity %**: same, against prior works.
- **Paraphrase / translation**: count + list with side-by-side spans and AI verdict; not in the %.
- **Citation integrity**: counts of supported / partially / unsupported / not-found claims per source.

## 12. Outputs

- **HTML report** (self-contained file): summary scores, run manifest, per-source colour
  highlighting, side-by-side match viewer, findings list filterable by layer/severity/origin, audit
  trail drill-down.
- **Annotated document**: DOCX → DOCX with Word comments anchored to spans (`python-docx` comments);
  PDF → PDF with highlight + note annotations (`pypdf`). Comment text: severity, message, suggestion,
  evidence reference.

## 13. Tech stack

| Part | Choice | Licence |
| --- | --- | --- |
| Engine | Python 3.12, managed with `uv` | — |
| CLI | `typer` | MIT |
| Config / schemas | `pydantic`, YAML | MIT |
| DOCX in/out | `python-docx` | MIT |
| PDF in | `pypdfium2` (+ optional `docling`) | Apache-2.0 / BSD (MIT) |
| PDF out | `pypdf` | BSD |
| Matching | own winnowing + `rapidfuzz` | MIT |
| Stemming | `snowballstemmer` | BSD |
| BM25 | own or `rank-bm25` | Apache-2.0 |
| HTTP | `httpx` | BSD |
| Templates | `jinja2` | BSD |
| Desktop | **Tauri v2** (Rust shell + web UI), engine as a sidecar | MIT/Apache-2.0 |
| Sidecar build | PyInstaller (one binary per platform) | GPL w/ bootloader exception (OK) |

**Avoided:** PyMuPDF (AGPL), bundling PyTorch by default (size). Embeddings come from the user's LLM server.

**Engine ↔ app**: the engine runs `serve` on `127.0.0.1` with a random port and a per-session token;
JSON API + Server-Sent Events for progress. The CLI and the desktop app use the same engine.

Project licence: **Apache-2.0**.

## 14. Repository layout

```
onyourbox-review/
  DESIGN.md
  engine/
    pyproject.toml
    src/review_engine/
      ingest/        docx.py, pdf.py, structure.py, citations.py, bibliography.py
      library/       store.py, matching.py, fetch/ (crossref, openalex, unpaywall, europepmc)
      detect/        normalize.py, winnow.py, align.py, quotes.py, numbers.py, refs.py, rules.py
      ai/            client.py, cache.py, schemas.py, verify.py, tasks/
      review/        pipeline.py, chunking.py, retrieval.py, findings.py, scoring.py
      report/        html/, docx_annotate.py, pdf_annotate.py
      profiles/      generic.yaml, medical-narrative-review.yaml
      prompts/en/    *.yaml
      cli.py, server.py
    tests/
  eval/              corpus manifests, issue injection, metrics
  app/               Tauri app (M3)
```

(`review_engine` is a placeholder until the project is named.)

## 15. Evaluation

Without measurement we can't honestly say what runs on 16 GB.

- **Test corpus**: an open-access (CC-BY) medical narrative review from PMC, in English, whose
  references are largely available as OA full text — downloaded at privacy level 1.
- **Issue injection**: a script produces a modified copy with 10–20 known issues — copied paragraph,
  close paraphrase, translated paragraph (from a source in another language), citation that does
  not support the claim, altered number, orphan citation, quote mismatch, inserted grammar errors.
- **Metrics**: recall/precision per issue type, per model tier; runtime; RAM.
- Ground truth is versioned in `eval/` so every change can be re-scored.

## 16. Roadmap

| Milestone | Scope | Done when |
| --- | --- | --- |
| **M1 — Deterministic engine (CLI)** | L0 ingest (DOCX, PDF), bibliography + citation parsing, source library + matching, winnowing similarity, citation/quote/number checks, privacy level 1 fetchers incl. retractions, HTML report | Runs on the test corpus; injected deterministic issues found; report readable |
| **M2 — AI layers** | LLM client + cache + verification, L2 triage, L3 tasks, L4 editorial, tiers, annotated DOCX/PDF output, eval harness | Eval scores for small/medium/large tiers documented |
| **M3 — Desktop app** | Tauri UI: projects, source folder management, LLM connection setup, run progress, report viewer | Full flow without terminal |
| **M4 — Release** | macOS installer first (signed/notarised), then Windows and Linux; docs; open-source release | A non-technical user installs and runs a review |

macOS first; Windows and Linux after M4's first release.

### Planned next

- **Check a paper from a public link.** Paste a public URL (DOI, arXiv, PMC / Europe PMC, journal article
  page, public preprint or shared-document link) instead of choosing a file: the paper is downloaded
  through the network module (privacy level ≥ 1, logged), as PDF or article HTML/JATS when available, and
  reviewed like a local file. Only openly accessible content: no login, no paywall workarounds, and a clear
  error when the link needs either. The link (not the text) is what leaves the computer.
- **Better search for articles and sources.** (a) More legal open-access routes for cited works that are
  not in PMC: OpenAlex / Unpaywall locations, arXiv, bioRxiv/medRxiv, institutional repositories (only
  OA copies with a known licence). (b) Finding *uncited* sources: search scholarly indexes (OpenAlex,
  Europe PMC full text, Crossref) with key phrases or claims of suspicious passages — this sends short
  text fragments, so it is privacy level 2, off by default and clearly labelled. (c) Semantic search over
  the local library of earlier checks with the built-in embedding model.

## 17. M1 status (2026-11-30)

Implemented as designed, with these deliberate differences:

- **Run output is `run.json` + `report.html`**, not a per-project SQLite DB yet. The project DB arrives
  with M2, where it is needed for the LLM cache and audit trail. The source library and the HTTP cache
  are SQLite already.
- **Extra exclusions** found necessary on real papers: boilerplate sections (author contributions,
  disclosures, …; profile `excluded_sections`), short phrases matched in ≥3 different sources
  (`common_phrase`), runs of numbers. Matches covering the same passage are grouped into one finding.
- **Open-access fetching** uses the official PMC open-data bucket on AWS; PMC's website blocks
  automated PDF downloads and we do not work around that. Unpaywall/other OA routes: later.
- **DOI existence** falls back to the doi.org handle API, so DataCite/Zenodo DOIs are not reported as broken.
- Evaluation: `eval/run_eval.sh` — 11/11 injected L1 problems found, 0 unexpected findings, identical
  results on re-run.

Known gaps for later: PDF output annotation (M2), author-year bibliographies are less tested than
numeric ones, PDF page furniture specific to some publishers (e.g. "How to cite" footers) can leak into
body text.

## 17b. M2 status (in progress)

AI layers implemented in `engine/src/review_engine/ai/`:

- `client.py` — OpenAI-compatible client (LM Studio, Ollama, llama.cpp, vLLM). JSON-schema structured
  output with automatic fallback (schema in the prompt + JSON extraction) for servers without it.
  Temperature 0, seed 7. SQLite cache keyed by sha256(model fingerprint + task + prompt version + full
  request); embeddings cached per text. The model fingerprint comes from the server's model metadata
  (LM Studio `/api/v0/models`, Ollama `/api/show`). Every call goes into the audit trail (`run.json` → `ai`).
- Connection: `onyourbox-review llm setup --url …` lists the server's models, picks a chat model and an
  embedding model (by name), tests both and saves `~/.onyourbox-review/llm.yaml`. Embeddings may come from a
  separate server (`embed_base_url`). No embedding model ⇒ lexical retrieval only, no paraphrase/translation layer.
- `verify.py` — every span the model quotes (paper or source) must be located in the text (exact,
  normalised, or fuzzy ≥ 90–97 depending on the task); unanchored output is dropped and counted.
- `index.py` — sources are cut into sentence windows (~90 words, one-sentence overlap, the source's own
  reference list removed); hybrid retrieval = reciprocal-rank fusion of BM25 and bge-m3 cosine.
- `stage.py` — tasks: similarity triage (L2: may lower severity, never the score), claim ↔ cited source
  support incl. numbers (L3; multi-reference claims are flagged only when all cited works were
  checked), uncited factual claims (L3; a citation in the same or the next sentence suppresses it),
  paraphrase/translation (L3; embedding candidates ≥ 0.80 cosine, sentences already matched by L1
  excluded, LLM verdict), editorial review per paragraph and reviewer comments per section (L4), and a
  reviewer report drafted only from verified findings (no recommendation unless asked).
- Prompts: `prompts/<lang>/<task>.yaml` (Jinja2, versioned), user overrides in `~/.onyourbox-review/prompts/`.
- Outputs: annotated DOCX (Word comments on the exact span; runs are split, formatting kept) and
  annotated PDF (highlights with the comment as pop-up text), plus report tabs “Reviewer report” and
  “Citations” (every checked statement with verdict and verified evidence) and an AI audit table.
- Robustness (after an independent review): any failure of one call, one item or the whole AI stage is
  contained and recorded (`run.json` → `ai.errors`); the deterministic report is always delivered. Model
  answers are coerced to the schema; spans must respect word boundaries and be unique (or inside the
  sentence region); citations belong only to their own sentence; duplicate findings are merged;
  paraphrase uses a second, sentence-level comparison (≥ 0.82) inside the closest source chunks;
  “translation” needs two different detected languages; `--no-cache` asks the model again.

Evaluation (PMC11646158, injected problems, 2026-12-01, `--no-cache`):

| Model | L1 | L3 | L4 | Unexpected | Clean paper, wall time |
| --- | --- | --- | --- | --- | --- |
| Gemma 4 26B A4B, tier medium, parallel 4 | 11/11 | 4/4 | 2/3 | 5 | 284 s, 149 calls |
| Gemma 4 E4B, tier small, parallel 2 (before tuning) | 11/11 | 3/4 | 3/3 | 3 | 527 s, 134 calls |
| Gemma 4 E4B, tier small, parallel 8 (after tuning) | 11/11 | 4/4 | 3/3 | 3 | 242 s, 128 calls |

What made the small model faster and better:

- Throughput. Generation is the bottleneck, not prompt processing. E4B (MLX 8-bit) generates only ~21 tok/s
  for one request, but scales almost linearly with concurrent requests: 42 / 82 / 98 tok/s at 2 / 4 / 8.
  Set the server's parallel slots to 6–8 for small models and match them with `--parallel`.
  Structured output costs nothing measurable, and no hidden reasoning tokens are produced.
- Output tokens. Schemas cap the list lengths and string lengths, editorial explanations are at most 12 words,
  triage drops the self-rated confidence, and uncited-claim calls skip paragraphs that are fully cited.
- Claim support quality. The claim prompt (v2) gives the source title and asks the model to quote the
  evidence and judge `same_topic` before the verdict, with one wrong-topic example. A hedged verdict with
  `same_topic=false` and a low best-chunk cosine is reported as a likely wrong citation. This catches the
  Alzheimer/cholangitis miscitation, and also flagged [45] in the original paper as a possible wrong citation (not verified independently).
- Paraphrase gets a `common_knowledge` verdict, so textbook sentences are not reported.

Determinism: with several parallel slots, batched decoding is not bit-exact. Rare answers loop until the
token budget runs out; these are retried once with 1.5× the budget, then recorded as failed. The answer
cache makes reruns reproducible (`max_tokens` is not part of the cache key).

## 17c. M3 status (in progress, 2026-12-01)

- `server.py` — `onyourbox-review serve`: stdlib HTTP server on 127.0.0.1, free port, per-session token
  (header or query), Host-header check against DNS rebinding, JSON API, Server-Sent Events for progress,
  a single worker thread (reviews are queued), cooperative cancel (checked at every progress step and
  between AI calls), history in `~/.onyourbox-review/runs/<id>/` (meta.json + outputs). Native file/folder
  dialogs via AppleScript on macOS; other platforms type a path (Tauri dialogs later).
- `service.py` — one review end to end (options → run → report, run.json, annotated copy, summary),
  shared by `check` and the server.
- `ui/` — plain HTML/CSS/JS, no build step, light/dark: new review, live progress, result with the report
  embedded, history, LLM settings (detect, test, save).
- `app/` — Tauri v2 shell: starts the engine, waits for `ONYOURBOX_REVIEW_READY <url>`, navigates the window
  there, stops the engine on exit (and the engine exits when the shell's pipe closes).
- Built with Rust 1.100 / Tauri 2.13: `OnYourBox Paper Review.app` (4.3 MB) and a .dmg; verified that the window
  loads the UI from the engine and that the engine stops when the app is killed.
- To do: open external links (DOIs) in the system browser, drag-and-drop of files.
- Release builds carry the engine, frozen by `app/scripts/build-engine.sh` (PyInstaller, one folder, ~92 MB) into
  `Resources/engine/`: pinned portable Python, hash-checked wheels no newer than macOS 13, the licences of what is
  included, and a smoke test that reviews a small paper before anything is bundled. The app is signed ad hoc;
  for notarisation the engine's files must be signed with the app's identity too (M4).

## 17d. Built-in AI and safer sharing (2026-12-01)

**Which model for which computer.** Small models were run on a MacBook Air M5 (24 GB) against a fresh
reference run of Gemma 4 26B-A4B on the same engine code (PMC11646158 with injected problems; temperature
0, seed 7). Two runs of one model agree 100%; Gemma 26B on old and current engine code agrees 94% on claim
verdicts, the realistic ceiling. "Same verdicts" = claim-support verdicts equal to the reference; "problems
found" = share of the reference's problems the model also reports.

| Model (GGUF Q4_K_M, llama-server) | Same verdicts | Problems found | Memory incl. bge-m3 | Notes |
| --- | --- | --- | --- | --- |
| Qwen 3.5 9B | 82% | 93% | ~6.5–7 GB | paraphrases 4/8, editorial 3/3; extra flags are defensible "partially supported" |
| Qwen 3.5 4B | 74–77% | 70% | ~5 GB | no failed calls |
| Gemma 4 E4B | 77% | 77% | | 31 failed answers, no paraphrases |
| Gemma 4 E2B | 82% | 73–78% | | no paraphrases, 30 truncated answers, slow |
| Qwen 3.5 2B / 0.8B | 52–67% | 17–20% | | not usable |

Offered by memory: below 8 GB no chat model (deterministic checks only); 8 GB → Qwen 3.5 4B; 16 GB →
Qwen 3.5 9B; 32 GB+ → Gemma 4 26B-A4B. Thinking is turned off (`reasoning_effort: "none"`,
`--reasoning off`). Embeddings: bge-m3 stays (hard benchmark, 8 pairs against 9,952 chunks: R@5 0.88 vs
0.75 for EmbeddingGemma 300M and Qwen3-Embedding 0.6B, 0.62 for EmbeddingGemma 2; Mistral's multimodal
embedding model is CLIP-style and was not suitable for text-to-text). Scripts: `eval/run_llama.sh`,
`eval/run_models.sh`, `eval/compare_models.py`, `eval/compare_embeddings_hard.py`.

**Built-in runtime** (`engine/src/review_engine/local/`):

- `catalog.py`: the offered files, pinned to a Hugging Face revision and sha256; all Apache-2.0 / MIT.
- `hardware.py`: memory (rounded to the marketed size) → recommended model.
- `store.py`: a model already on the computer is used in place: `~/.onyourbox-review/models`, LM Studio's
  folders (same file name and size), Ollama's blobs (same sha256, or a manifest under a known name).
  Otherwise one resumable download from huggingface.co, checked against the sha256 before use.
- `runtime.py`: for each review, two `llama-server` processes on free 127.0.0.1 ports (chat; bge-m3 with
  `--embeddings`), stopped when the review ends so the memory is free while the app is idle.
- Config: `LLMConfig.source` is `builtin` or `server`. Before anything is saved, the built-in models are
  used if they are already on the computer. Settings shows one status line, the recommendation with
  Download / Use, other models, "No AI" and, folded, "Use my own AI server".
- Bundling: `app/scripts/fetch-llama.sh` puts a pinned official llama.cpp release (b12445, sha256-checked)
  with only the libraries `llama-server` loads into `app/src-tauri/resources/llama/` (~30 MB); the shell
  passes it to the engine as `ONYOURBOX_REVIEW_LLAMA_SERVER`. For notarisation these files must be signed with
  the app's identity (M4).

**Safer sharing.** The licence of each open-access copy is recorded from Europe PMC when it is downloaded
(and filled in for earlier downloads when they are reused). "Share with open-access articles" puts only
fetched PDFs under a Creative Commons or public-domain licence into the .zip; the user's own PDFs and
everything else are listed by DOI, and the report inside links only the included files. Network responses
are capped (20 MB, 100 MB for a PDF).

## 17e. Citation linking measured (2026-12-02)

**Benchmark.** `eval/citations.py` downloads 34 CC BY PMC open-access papers from 2023 (17 journals × 2,
numbered and author-year styles) and uses the JATS `<xref ref-type="bibr">` links as ground truth. Each
paper is checked as its PDF and as a DOCX rebuilt from the XML in the journal's own citation style
(superscripts included). `perturb` misspells a surname or shifts a year by one in 30% of single-key
author-year citations.

| Input | Recall | Precision |
|---|---|---|
| DOCX, rules only | 0.985 | 0.999 |
| PDF, rules only | 0.917 | 0.938 (lower bound: table/algorithm citations differ in the XML) |
| DOCX + perturbed names, rules → with AI | 51% → 98% linked correctly, 0 wrong |
| DOCX + perturbed years, rules → with AI | 62% → 78% |

The AI numbers are for the smallest recommended model (Qwen3.5-4B Q4_K_M, 2 parallel slots, ~50 s for the
whole set); larger models should only do better.

**Rules (L1), in order.** Exact first author + year; tie-breaking by year suffix, second author and "et al."
(≥3 authors); a unique near match (name similarity ≥85 with the same year, or the exact name with the year
±1) is linked **and** reported as a minor `citation_mismatch`. Ingest fixes found by the benchmark:
"(1)"-style numeric citations, page locators ("2020, p. 526", "1861: 496"), possessives ("et al.'s (2021)"),
name particles, maths superscripts (R², I², units) and footnote superscripts are not citations, decimal-comma
intervals, "1 Ma Y" numbering, "How to cite this article" boxes, PDF entries split after "," or "/".

**AI fallback (L2, task `citations`).** Only the citations the rules leave open — several near candidates,
or a tie — are sent to the model with their sentence and at most six candidate entries; it answers a
candidate number or 0 and can never link outside that list. The answer is stored in `Citation.ai_links` and
the link is reported as a `citation_mismatch` the author should correct. Runs before the citation checks
whenever an AI model is configured; the same client is reused by the later AI stages.

**Built-in server lifecycle.** Every llama-server the engine starts writes `<home>/run/llama-<pid>.pid`; the
engine stops them on exit (stdin closed, SIGTERM, normal end) and, on start, stops any left over by a crash
(only processes that are still llama-server). The app waits 5 s for the engine to shut down before killing it.

**Paper from a link.** The paper field also takes a link, a DOI or a PMC id. The engine downloads only that
page and, if it is an HTML page, the PDF it declares (`citation_pdf_url` / `<link rel=alternate type=pdf>`);
when the publisher refuses programs (403) or the page has no PDF, the open-access copy is taken from the PMC
bucket via the DOI (Europe PMC). Only a PDF or DOCX is accepted (checked by its first bytes, ≤100 MB); it is
saved in the run folder as `paper/paper.pdf` and checked like a chosen file. Tested on PLOS, Nature, Cureus
(403 → PMC) and a PMC id.

## 17f. Web sources (2026-12-02)

Papers also cite web pages (organisation fact sheets, reports, news, blogs). These are now sources like PDFs:

- **Sources folder** takes PDF, Word (.docx), web pages saved from a browser (.html/.htm) and text (.txt/.md);
  the earlier-papers folder too. Web pages are read without running scripts: menus, headers, footers, cookie
  banners, share bars and forms are dropped, and the `<article>`/`<main>` part is kept when the page marks one
  (`ingest/webpage.py`). Files without pages have no page numbers in the report.
- **References with a web address** (`Reference.url`, rejoined when a PDF line break split it; doi.org links
  are DOIs) and an access date (`Reference.accessed`, from "Accessed 12 March 2021", "[cited 2021 Mar 12]",
  "Retrieved …"). They are matched to a source by address (canonical link, og:url, or Chrome's "saved from
  url" comment) before the title match.
- **Download** (privacy level 1, "Look up references online"): for a reference with an address and no
  article found by DOI, the page is fetched once (`fetch/web.py`). A PDF is kept as a PDF; an HTML page needs
  ≥150 words of readable text. Otherwise (404, the site gone, a cookie wall, a JavaScript-only page) the
  Internet Archive copy closest to the access date (or the year) is used, fetched with `id_` (the page as
  archived). Saved as origin `web`; reused on later checks by address without network.
- **Dead links**: a 404/410 or a site that no longer exists gives a minor `reference_url_dead` finding,
  saying whether an archived copy was used. A 403 or a cookie wall is not reported (the page exists).
- **Safety**: only addresses whose every DNS address is public are opened, and every redirect is checked
  again (no router pages, local servers or cloud metadata from a hostile reference list); ≤50 MB; nothing the
  page links to is loaded.
- **Report**: web sources link to the page, or to the archived copy that was compared. **Sharing**: web
  pages are never put in the shared archive; they are listed by address.

**Measured.** Addresses in the reference lists of the 34 PDFs of the citation benchmark, against the JATS
`<ext-link>`s: 49/56 (87.5%) found exactly. PDFs break addresses over lines ("https://www. who.int",
"salud. gob.ec", "uspreventi veservices…", zero-width spaces after hyphens); a piece is joined when it looks
like more address. The misses are hyphens the PDF itself drops at a line end ("the-state" → "thestate"),
which can't be told apart from a word break. On PMC10756509 (9 web references, Ecuadorian government
sites, PAHO, news): all 9 downloaded and compared.

**Speed.** Europe PMC took 4–60 s per request during these tests (`resultType=core` the slowest), and the
reference check asked once per reference: 55 references took 11.7 min. Now Crossref is asked per reference
(<1 s) and Europe PMC once for all DOIs (`DOI:"a" OR DOI:"b"`, `lite`); the licence of a downloaded
open-access copy comes from the PMC bucket's metadata (`metadata/PMCxxx.N.json`, `license_code`). Same paper:
66 s, same findings and sources. Every download also has a total deadline (180 s), so a server sending
bytes slowly cannot stall a check. `eval/run_eval.sh`: still 11/11, 0 unexpected, 3 min.

## 17g. Apple's on-device model, and a bundled small model (study, 2026-12-06)

**Question.** Can a Mac-only version use the model built into macOS (Apple Intelligence, `FoundationModels`)
so users install nothing else? Or failing that, which small model could we fine-tune and ship inside the app?

**How it was tested.** `eval/apple/afm-server.swift` (test tool, not product code) serves Apple's model behind
the OpenAI-compatible endpoints the engine already uses: JSON Schema → `DynamicGenerationSchema`, greedy
sampling, and `NLContextualEmbedding` (mean-pooled) or `NLEmbedding` sentence vectors for `/v1/embeddings`. The
engine ran unchanged. `eval/apple/run_apple.sh` scores it like `eval/run_llama.sh` (same paper, same reference
run). Machine: MacBook Air M5, 24 GB, macOS 27.0.1 (26A434); the scores in the table were measured again on 2026-12-27
on macOS 27.3.1 (26C91).

**Findings.**

| | Apple on-device model | Qwen 3.5 4B (built-in, 8 GB tier) | Qwen 3.5 9B (16 GB tier) |
| --- | --- | --- | --- |
| Injected AI problems found (8: miscitation, altered number, uncited statistic, paraphrase, translation, 2 misspellings, agreement) | **4/8**, with and without the text fallback | 7/8 | 8/8 (7/8 on the 12-27 engine) |
| Same claim verdicts as Gemma 26B / its problems found | 67% / 70% (65% / 67% without the fallback) | 74% / 70% | 82% / 93% |
| Failed calls | 49/158 refused; 0/158 with the text fallback | 0 | 0 |
| L1 (deterministic) | 11/11 | 11/11 | 11/11 |

The Qwen and Gemma runs date from 2026-12-01, before the citation-linking and web-source changes of 12-02;
the Apple runs use the engine of 2026-12-27.

Apple's model found the miscitation, the uncited statistic and "reserch" in both modes, "significent" only without the
fallback and the paraphrase only with it. It missed the altered number, the translation and the agreement error in both.

**Correction (2026-12-27).** This table first gave Apple 1/8. On 12-02 a run without AI had rebuilt the test paper
without the AI problems, so the runs of 12-06 were scored on a text that did not contain them. `eval/run_eval.sh` now
keeps a fixed AI baseline so this cannot recur. The new runs also exposed an engine bug, now fixed: a category outside
the list (possible when a server does not enforce the schema) stopped the AI stage and discarded all its findings.

- **Refusals.** "May contain sensitive content" (`LanguageModelError.refusal`) on 39% of the calls (31% on macOS 27.3.1) for an ordinary
  review (gut microbiome and Alzheimer's). Sexual and reproductive health (abortion, STIs, HIV PrEP, emergency
  contraception) is refused every time in structured mode, with `.default` and with
  `.permissiveContentTransformations`; the same prompts pass as plain text. With a plain-text retry (schema in
  the instructions), all 60 refusals were answered; 9 answers then had broken JSON (12-06 runs).
- **Languages.** 24 locales, no Romanian (`supportsLocale(ro_RO) == false`). It does not refuse Romanian: the
  editorial task "corrects" a Romanian paragraph by translating it into English. L4 for Romanian papers is not
  possible; the RO↔EN translation check depends on embeddings (below).
- **Context.** 8192 tokens (input + output) on macOS 27; enough for every task at tier medium (largest prompt:
  section critique, ~4.2k tokens).
- **Speed.** ~39 tok/s for one request, ~50 tok/s total from 2 concurrent requests up (llama.cpp scales to
  ~98 tok/s at 8 for Gemma E4B); measured in isolation. The full reviews took 9 min (with fast-failing
  refusals) and 20 min (with the plain-text retries), parallel 2, but other tests shared the machine during
  both: upper bounds, not benchmarks.
- **Embeddings.** Hard benchmark (`compare_embeddings_hard.py`, 8 pairs vs 9,952 chunks): `NLContextualEmbedding`
  R@5 0.50 and 177/181 false alarms; `NLEmbedding` sentence (English only) R@5 0.38; bge-m3 0.88. Apple's
  embeddings cannot replace bge-m3, so "no other model" would mean no paraphrase/translation check and lexical
  source search only.
- **No fine-tuning.** Adapters (`SystemLanguageModel(adapter:)`) are obsoleted in macOS 27; Apple's adapter
  toolkit stops at 26.0 and points to Core AI for custom models.
- **Determinism.** Greedy sampling, no seed; the model changes with OS updates, so the fingerprint must include
  the OS build (the bridge exposes it). The answer cache keeps reruns identical, as with other servers.
- **Which Macs.** Apple silicon (M1 or later), macOS 26+ for `FoundationModels`, Apple Intelligence turned on
  (7–8 GB of storage for the model), not bought in mainland China. Not Intel Macs. Apple's documentation gives
  4096 tokens per session for the on-device model on macOS 26 (`contextSize` exists from 26.4); 8192 was
  measured here on macOS 27: on macOS 26 the medium tier's section critique would not fit. Apple Intelligence
  requires the Mac's language and Siri's language to be the same supported language; Romanian is not one, so
  a Mac set to Romanian has no Apple model unless the user switches the system to, e.g., English.
- **Privacy.** `PrivateCloudComputeLanguageModel` is available on macOS 27, but it sends text to Apple's servers:
  excluded (§2 "Local first").

**Decision (proposed).** Do not make Apple's model the AI of the Mac version. It is free to install but
finds about half of the injected problems (4/8, Qwen 3.5 4B 7/8), refuses common medical topics, does not handle Romanian and cannot be tuned. Easy installation comes
from bundling instead: the app already ships `llama-server` (~30 MB); ship a small model with it, so a new user
downloads one .dmg and has AI working offline on first launch. Apple's model may stay an optional,
clearly-labelled "basic" source for English papers on Macs where the user declines any download (claim
support, triage, paraphrase verdicts only), if it is worth the maintenance. That is a later decision.

**Plan: a small model fine-tuned for our tasks.**

1. *Teacher data.* The engine's AI calls are narrow and logged (task, prompt, JSON answer). Run a strong model
   (Gemma 4 26B now, larger if available) over many papers: the 34 CC BY papers of `eval/citations.py`, more PMC
   open-access papers across fields, and Romanian papers (with consent or open licence). Use the verified
   answers only (evidence spans found, §6). Add Romanian editorial examples. Target ~10–20k examples over
   claim support, triage, paraphrase, uncited claims and editorial. Keep the eval paper out of training.
2. *Students.* Qwen 3.5 2B and 4B (Apache-2.0, 201 languages; 2B without tuning was not usable: 17–20% of
   problems found). Possibly Gemma 4 E2B (Apache-2.0). LoRA with `mlx-lm` on a Mac (≥24 GB is enough for 2–4B),
   then fuse and convert to GGUF Q4 for the bundled `llama-server`.
3. *Gate.* The tuned 2B must reach the current 4B on this eval (≥ 7/8 injected problems, ≥ 74% same verdicts,
   0 failed calls) and keep Romanian editorial working, measured on a held-out Romanian paper. If 2B misses,
   bundle the tuned 4B (~2.7 GB).
4. *Embeddings.* Keep bge-m3 (0.6 GB) unless a smaller multilingual model scores as well on the hard
   benchmark and on a Romanian↔English pair set. Candidates: IBM Granite Embedding Multilingual R2 (311M and
   97M, Apache-2.0). Liquid's LFM2.5 Embedding/ColBERT 350M list 11 languages, without Romanian.
5. *Shipping.* Model files inside the app bundle (signed, notarised with the app, M4), or one download during
   first launch from our own release, checked by sha256 as now. Memory: ~2–4 GB in use during a review, so
   8 GB Macs work. The same runtime also covers Intel Macs (CPU only, slow) and Windows/Linux, if wanted.

**Step 1 tooling.** `ONYOURBOX_REVIEW_CAPTURE=<file.jsonl>` (off by default, not part of the cache key) makes the
client append every answered call (task, prompt version, system and user messages, schema, parsed answer,
cached or not) to a file; `ONYOURBOX_REVIEW_CAPTURE_TAG` labels the lines. `eval/distill/teacher.sh` reviews the
open-access papers of `eval/data/citations/` with the teacher (own home, library and cache under
`eval/data/distill/`, resumable, the evaluation paper PMC11646158 excluded, never `Test/`).
`eval/distill/build_dataset.py` filters the answers per task with the engine's own span checks, orders the
JSON keys as the schema does, splits train/validation by paper and writes chat-format JSONL for `mlx-lm`. The
teacher is the reference run's own model (`gemma4-local`: Gemma 4 26B-A4B, MLX 8-bit, same fingerprint), served
by LM Studio on another Mac through LM Link with 3 parallel slots.

**Not chosen.** Liquid's LFM2.5 chat models: good speed, but no Romanian (1.2B: 8 languages; 2.6B: 16), and the LFM Open License stops free commercial use above US$10M annual revenue, which does not fit
an Apache-2.0 app that others may redistribute. Apple adapters: removed in macOS 27.

## 17h. Neutrino-2 (study, 2026-12-27)

Fermion Research's Neutrino-2 (26B compressed to 4.6 GB on disk), served by its own runtime (`fermion serve`,
fermion-research 0.3.42), against Qwen 3.5 9B (Q4_K_M, llama-server). Same engine, same paper with all 19 injected
problems, tier medium, temperature 0, seed 7, 4 parallel requests, bge-m3 embeddings, MacBook Air M5 24 GB.

| | Neutrino-2 | Qwen 3.5 9B |
| --- | --- | --- |
| Injected AI problems found | **8/8** | 7/8 (missed the translation) |
| L1 (deterministic) | 11/11 | 11/11 |
| Same claim verdicts as Gemma 26B / its problems found | 69% / 100% | 80% / 93% |
| Extra claim problems not in the reference | 20 | 11 |
| Claims judged fully supported | 18/64 | 30/66 |
| Failed calls | 1/158 (invalid JSON in a section critique, repeatable) | 0/158 |
| Memory | 6.2–6.5 GB without bge-m3 | ~6.5–7 GB with bge-m3 |

- **Too strict.** It misses little but calls many supported claims "partially supported", which fills the report.
- **Speed.** About the same as Qwen 9B: 4,623 s of AI time (21 min) for a full uncached review, against 4,714 s for
  Qwen on 12-01. The runs in the table reused cached answers, so their times are not comparable.
- **Romanian.** On a short text with 6 planted errors both located all 6; Neutrino's corrections were better. Both also
  "corrected" some correct wording. Too small a sample to rank them.
- **Licence.** Fermion Community License 1.1: free for personal, research and educational use and for organisations under
  US$1M revenue and US$1M funding (commercial use must be registered); others need a commercial licence. Redistribution
  binds every recipient to it and requires "Powered by Neutrino, Fermion Research". Its outputs may not be used
  to train other language models, so it cannot be a teacher for §17g.
- **Runtime.** Tested only with Fermion's own server, not with the bundled `llama-server`.

**Decision (proposed).** Not offered as a built-in model; Qwen 3.5 9B stays for 16 GB. Users can connect it themselves
through "Use my own AI server". One paper only: small differences are not conclusive.

## 18. Open questions

- Project name: settled — OnYourBox Review (2026-12-27).
- LLM connection: settled — any OpenAI-compatible server; development used LM Studio with Gemma 4 26B A4B + bge-m3.
- Whether to support LanguageTool in v1 or leave editorial entirely to the LLM.
