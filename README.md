<img src="engine/src/review_engine/ui/mark.svg" width="64" alt="">

# OnYourBox Paper Review

**Review research papers with evidence you can inspect.**

[![tests](../../actions/workflows/tests.yml/badge.svg)](../../actions/workflows/tests.yml)
[![licence: Apache-2.0](https://img.shields.io/badge/licence-Apache--2.0-blue.svg)](LICENSE)

Local, evidence-first review of scientific papers: similarity against cited and uncited sources,
citation and reference integrity, quotation checks, retraction checks — and, from M2, AI review with a
local LLM: built into the app, or your own LM Studio / Ollama / llama.cpp server. The local comparison runs on your computer.
You can turn off reference lookups or explicitly supply keywords for Europe PMC. See
[DESIGN.md](DESIGN.md).

## Download for Mac · Beta

[Download the DMG from GitHub Releases](https://github.com/AlinPintilie/onyourbox-review/releases/latest)
for **Apple silicon (M1 or newer), macOS 13.3+**. Open the DMG and drag **OnYourBox Paper Review**
to Applications. Eject the disk image and launch the app from Applications. Python and the
local AI runtime are included. AI models are optional separate downloads.

The beta uses ad-hoc signing and is not notarized by Apple. Only use the official release.
Each release includes SHA256SUMS.txt. The app checks GitHub for updates at startup.
Turn this off in **Settings → App updates** for offline use. **Check for updates** works
on demand. Choose **Install and restart** to confirm a signed update. Local reviews,
models and settings stay in your data folder. Browser installations update separately.

> **Not a verdict.** The report points to passages worth checking. It does not prove plagiarism or
> misconduct, and the AI layers can be wrong. Every finding needs a human reading of the paper and the
> source before any decision is taken.

## Install with a coding agent

Copy the entire prompt below into a coding agent **on the laptop where you want to run the app**.
The browser version runs locally and needs Git and Python 3.11 or newer. No model, API key,
Node.js or Rust is needed for the initial review.

```text
Install and launch OnYourBox Paper Review on this computer. Use the local browser UI.
Please perform the steps yourself and reply in my language.

1. Check my OS, Git and Python (3.11+ with venv and pip). If a prerequisite
   is missing, explain what is needed and ask before making system changes.
2. Clone https://github.com/AlinPintilie/onyourbox-review.git from main into
   a new user-owned folder. Never overwrite an existing checkout or my data.
3. From the repository root, create a virtual environment with
   python3 -m venv .venv (Windows: py -3 -m venv .venv). Check its version.
   Run .venv/bin/python -m pip install ./engine
   (Windows: .venv\Scripts\python.exe -m pip install ./engine).
4. Verify the installed command with .venv/bin/onyourbox-review serve --help
   (Windows: .venv\Scripts\onyourbox-review.exe serve --help).
   Launch that same command with serve --open instead of serve --help.
   Keep the server running on its default loopback address in a separate
   terminal. Verify the app loads. Keep the session URL and token private.
5. Leave AI unconfigured. Do not download models or open personal documents.
   Tell me where you installed it, how to stop it with Ctrl+C and the exact
   command to reopen it later. If anything fails, report the failing step
   and the error with sensitive information removed.
```

For a first offline check, choose **New check**, select a sample DOCX or PDF,
leave AI off and uncheck **Advanced → Look up references online**. For AI features, see [AI models](#ai-models).
For a manual setup, see [Install (development)](#install-development).

## Example report

![OnYourBox Paper Review summary showing one missing reference and three checks in a fictional urban shade study](docs/example-report.png)

This offline review used a fictional paper and invented references. Citation [3] has
no bibliography entry. Select **Show in paper** to inspect the passage in context.

## Continue a review on another computer

1. Open a finished check and choose **Share → Export portable review**. Keep the
   original DOCX or PDF available and unchanged. The app reveals `portable-review.zip`.
2. Transfer the ZIP privately. **It is unencrypted and includes the original manuscript**
   with its metadata, findings, evidence excerpts, AI suggestions, accepted changes and
   author answers, manual edits and the change log, including earlier wording.
   Only import archives from people you trust.
3. On the other computer, use a version with **Import review** in the sidebar.
   Choose the ZIP without unpacking it. Each import creates a separate history entry.
   Open **Review manuscript** to continue. No model or online check is needed.

The app rebuilds the report and annotated copy locally. Source PDFs, model settings
and network logs stay on the original computer. Links to offline sources may require
the same library. The limit is 128 MiB for the archive and its unpacked contents,
including up to 32 MiB of review data. **Share report only** and **Share with
open-access articles** produce reading copies that cannot be imported.

## What M1 checks

| Check | How |
| --- | --- |
| Text similarity | Source fingerprints and word alignment for passages ≥ 8 words, including continuous wording across adjacent paragraphs |
| Local library | Add individual articles or all eligible articles from earlier checks |
| Optional discovery | Search Europe PMC with your own keywords and try up to three open-access PDFs |
| Exclusions | bibliography, boilerplate sections (contributions, disclosures…), quoted + cited text, common phrases found in 3+ sources |
| Copied text vs citation | copied from a cited source without quotes · from a bibliography source not cited there · from a source missing from the bibliography |
| Self-similarity | `--prior` folder with your earlier works, scored separately |
| Citations ↔ references | unresolved citations, never-cited references, citation order (Vancouver/AMA), duplicate references |
| Quotations | quoted text verified verbatim against the cited source PDF; quotations without citation |
| Reference registry (privacy 1) | DOI resolves, title/year match, **retractions and expressions of concern** (Crossref + Retraction Watch, Europe PMC) |
| Sources | PDFs matched to references by DOI or title; `--fetch-missing` downloads open-access PDFs (PMC open-data bucket) |
| Numbers | figures in the abstract that the body does not contain |
| Profile rules | required sections / mentions (e.g. narrative review: aim, search approach, limitations) |

## What the AI layers add (M2, optional)

| Layer | Check | Guard rails |
| --- | --- | --- |
| L2 | Triage of every copied passage: needs quotation marks / missing citation / standard wording | can lower a severity, never the similarity score |
| L3 | Does the cited source support the sentence? (supported, partially, not supported, contradicted, not found) incl. numbers | evidence quote must be found verbatim in the source |
| L3 | Factual statements without a citation | the sentence must exist; a citation in it or the next sentence suppresses it |
| L3 | Close paraphrase and **translation** of sources (EN↔RO…) | multilingual embeddings find candidates, the LLM classifies |
| L4 | Language: grammar, spelling, clarity, terminology — in the paper's language | the span must exist in the paragraph |
| L4 | Reviewer comments per section and a draft reviewer report | built only from verified findings |

Output in the paper's own format: `paper.reviewed.docx` with Word comments (or `paper.reviewed.pdf`
with highlights), next to `report.html`.

### Checking language suggestions

Summary, Paper and Review manuscript use **Fix**, **Check**, **Optional** and **Language**.
**Author questions** shows a subset of those findings. These questions count once in the total.
Select **Language** for confirmed corrections and optional style choices. The engine
checks each proposed replacement after generation, including cached suggestions. This step
does not send text to a model or web service. Following a reference link opens it separately.

- **Verified** identifies the specific check that passed, such as a spelling rule,
  title match, explicit profile preference or verbatim match to a cited sentence.
  Always review scientific meaning and quotation requirements.
- **Contradicted** flags a conflict with a rule, a published name or a cited value.
- **Unverified** includes unresolved citations, ambiguous style choices and partial matches.
  A nearby quote or paragraph reference alone cannot confirm a change.

Suggestions that conflict with sources, are incomplete or lack support are hidden from
the main review. See **Sources → Technical details → Language screening log** for the local audit.
In **Review manuscript → Author questions**, keep the original with an optional reason, save a draft
or defer a decision. A draft only changes the Word copy after **Apply to copy**. Answer
notes are omitted from reading copies and included in portable reviews.

For DOCX manuscripts, choose **Edit text** and select a paragraph, or double-click it.
**Save changes** records the edit locally. **Change log** lets you compare versions
and preview earlier wording. **Open revised Word** creates a copy and preserves the
original file. Edits that would alter citations or cross protected Word fields may
require manual editing in Word.

Coverage is intentionally limited. English rules live in `review/editorial_rules.py`.
An optional `publisher-headings.json` in your local library maps DOI strings to
publisher headings you have checked. Keep it private. Matching headings may be
quoted in reports, so review their contents before sharing. Add exact style substitutions under `editorial_preferences`
in a local review profile, for example `editorial_preferences: {"colour": "color"}`.
Scientific text checks use indexed sources linked to the edited sentence.
Each new run records the evidence in `findings[].data.verification` and totals in
`manifest.editorial_verification`. Older checks are assessed in memory when the report
is regenerated. Accepting a correction remains a separate decision.

For optional medical vocabulary checks, download descriptor XML from
[NLM MeSH](https://www.nlm.nih.gov/databases/download/mesh.html). From `engine` with
the environment activated, run `python tools/import_mesh.py --year 2027 < desc2027.xml`
using the year of your download. Pass `--library DIR` for a custom library.
The local index stores headings and entry terms. MeSH is a vocabulary maintained by
the US National Library of Medicine. Matches do not establish clinical correctness.

### AI models

**Built in (default in the app).** Settings recommends a model for the computer's memory (8 GB: Qwen 3.5
4B, 16 GB: Qwen 3.5 9B, 32 GB+: Gemma 4 26B; below 8 GB the checks run without AI), uses it in place when
LM Studio or Ollama already has it, or downloads it once from Hugging Face (2.7–17 GB, checked by sha256)
together with the bge-m3 embedding model (0.6 GB). The app starts llama.cpp's `llama-server` for each
review and stops it afterwards. How the models were chosen: [DESIGN.md §17d](DESIGN.md).

**Your own server.** Any OpenAI-compatible server works (LM Studio, Ollama, llama.cpp server, vLLM). Load a chat model
(e.g. Gemma 4 26B, Qwen 3 14B/27B; ≥ 4B for the small tier) and, recommended, a multilingual embedding
model (`bge-m3`), then:

```bash
engine/.venv/bin/onyourbox-review llm setup --url http://localhost:1234/v1   # detects, tests and saves the models
engine/.venv/bin/onyourbox-review llm test
```

Without an embedding model the paraphrase/translation check is skipped and source search is lexical
only. `--no-ai` runs the deterministic checks only. AI answers are cached per model fingerprint and
prompt version, so a re-run gives the same report.

## Install (development)

```bash
cd engine
python3.12 -m venv .venv
.venv/bin/pip install -e '.[dev]'
```

## Use

Existing installations keep their saved checks, AI settings and source library. The engine
uses the previous data directory when the new one does not exist. Set `ONYOURBOX_REVIEW_HOME`
to select a directory explicitly. The previous command remains available as an alias.

```bash
engine/.venv/bin/onyourbox-review check my-paper.docx \
  --sources ./my-sources \           # PDFs of the cited works (any file names)
  --profile medical-narrative-review \
  --fetch-missing \                  # download open-access PDFs of missing sources
  -o ./review
open review/report.html
```

### Check for reuse beyond the bibliography

Select a **Comparison sources** folder, or use **Local library** to add individual articles or all eligible
articles. A previous sources folder remains selected until you clear it. Use **Advanced → Your earlier papers**
to score your own work separately. The app copies sources into `~/.onyourbox-review/library`.
A file supplied as earlier work stays out of automatic library comparisons. You can explicitly supply it
as a regular comparison source for another run. Remove drafts before comparing.

From the CLI, run `onyourbox-review library list` and repeat `--library-id ID` for selected articles,
or use `--all-library`. The threshold `--min-words N` defaults to eight and cannot be lower.

**Advanced → Find additional open-access articles** requires online lookups. The CLI equivalent is
`--privacy 2 --search-terms "coastal sediment transport"`. You can also paste a DOI or its doi.org link.
Europe PMC receives the search terms you enter. The engine tries up to three open-access articles
and looks for the main PDF in the PMC archive. The report lists the files actually compared.
See [scope and evaluation](docs/similarity-plan.md), including the live search and PDF checks.

Output: `report.html` (self-contained) and `run.json` (everything, incl. run manifest and network log).
Same input + same configuration ⇒ identical results.

## Desktop app (M3)

The app is a thin Tauri window around the same engine: the engine runs `onyourbox-review serve` on
127.0.0.1 (free port, per-session token) and serves the UI; the window shows it. It is kept deliberately
simple: **Check a paper** (paper, optional folder of cited PDFs, type of paper, AI on/off; everything else under
*Advanced*), a step-by-step progress view, and the result with one main action (**Open in Word with
comments**), **Share…** (a .zip for colleagues) and a small menu for the rest. The report opens on a
**Summary** that says what to fix first (findings grouped as *Fix*, *Check*, *Optional*; language suggestions
hidden until asked for), then **Paper** (the text with highlights and Previous / Next), **Reviewer comments**
and **Sources**. Settings holds the local AI connection. Checks are kept in `~/.onyourbox-review/runs/`.

Without building anything, the same UI runs in your browser:

```bash
engine/.venv/bin/onyourbox-review serve --open
```

Build the desktop app (macOS only for now; needs Rust: https://rustup.rs, and Node for the Tauri CLI):

```bash
cd app
npm install
npm run dev        # development window, uses engine/.venv
# Release builds require the matching Tauri signing key in TAURI_SIGNING_PRIVATE_KEY.
npm run build      # OnYourBox Paper Review.app + .dmg in src-tauri/target/release/bundle/
```

`npm run build` also runs `scripts/build-engine.sh`, which freezes the Python engine (PyInstaller, on a pinned
portable Python) into the app, so the installed app needs neither Python nor this repository. It requires
macOS 13.3 or later on Apple silicon. The app is not notarised yet: a copy downloaded from the internet has to
be allowed once in System Settings > Privacy & Security. After changing the dependencies in
`engine/pyproject.toml`, run `scripts/build-engine.sh --lock` to refresh `engine/packaging/requirements.txt`.

Both first run `scripts/fetch-llama.sh`, which puts a pinned, checksum-verified llama.cpp release
(`llama-server`, MIT) into `src-tauri/resources/llama/` for the built-in AI. When running the engine from
the repository, `llama-server` is taken from `ONYOURBOX_REVIEW_LLAMA_SERVER` or the `PATH`
(`brew install llama.cpp`).

The development build starts the engine from `engine/.venv`; set `ONYOURBOX_REVIEW_ENGINE` to use another
`onyourbox-review` executable.

### Publishing macOS updates

Bump the version in the Tauri config, Cargo package and lock, npm package and lock,
engine pyproject and Python package. Merging the config change into `main` triggers
the Release macOS workflow. It skips existing releases. Maintainers can also run it
manually on `main`. The `macos-release` environment must have the dedicated
`TAURI_SIGNING_PRIVATE_KEY` secret. Its public counterpart is in the Tauri config.
Keep a protected backup of the private key outside this repository. A different
key cannot update existing installations.

## Evaluation

```bash
./eval/run_eval.sh          # downloads an open-access PMC review, injects 11 known problems, scores
```

Current result on PMC11646158 (Cureus narrative review, 71 references, 45 open-access sources):
**11/11 injected problems found, 0 unexpected findings**. On the unmodified paper the engine also
points out that Crossref links reference [29] to an expression of concern (2020).

Citation linking (34 CC BY PMC papers, JATS links as ground truth; needs ~330 MB in `eval/data/`):

```bash
cd eval && ../engine/.venv/bin/python citations.py fetch
../engine/.venv/bin/python citations.py score [--docx]        # rules: DOCX recall 0.985, PDF 0.917
../engine/.venv/bin/python citations.py perturb --ai          # misspelt names / wrong years, AI on port 8091
```

The AI task `citations` (on by default when a model is set) links only the citations the rules could not.

A paper can also be checked from a link: `onyourbox-review check https://doi.org/10.1371/journal.pone.0285815`
(or paste the link in the app). The article's PDF, or its open-access copy from PubMed Central, is downloaded.

Sources can be PDFs, Word files or web pages saved from the browser (.html). With "Look up references online",
the web pages cited in the reference list are downloaded too (or their Internet Archive copy when the link
is dead), and dead links are reported.

Tests: `cd engine && .venv/bin/python -m pytest`.

## Privacy

The paper is read on your computer. The table describes the data each service receives.

| Service | When | What it receives |
| --- | --- | --- |
| Crossref (api.crossref.org) | privacy level 1 (default) | DOIs and reference strings from the reference list |
| Europe PMC (ebi.ac.uk) | privacy level 1 or higher | DOIs from the reference list |
| Europe PMC keyword search | privacy level 2 with explicit terms | Keywords you enter |
| doi.org | privacy level 1 | DOIs, to check they are registered |
| PMC open-access bucket (pmc-oa-opendata.s3.amazonaws.com) | Missing-source downloads or keyword search | PMC IDs of candidate articles |
| Hugging Face (huggingface.co) | only when you click Download in Settings | the request for a model file |
| your own AI server | only if you set one up | the paper's text, to that server only |

For offline checking, use a local paper with `--privacy 0` and either built-in AI or `--no-ai`.
Pasting a paper link requests a download. Reference and discovery requests are listed in `run.json`.
Manual search terms stay in the local app run options and are omitted from the report network log.
An optional contact e-mail (`--contact-email`), if you give one, is sent to Crossref as its "polite pool" contact.

**Sharing.** "Share with open-access articles" includes only articles the app downloaded under an open
licence (Creative Commons or public domain); your own PDFs and all other sources are listed by DOI, never
copied into the archive. The archive does contain your paper and the report: share it only with people
allowed to read them.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md), the [Code of Conduct](CODE_OF_CONDUCT.md) and, for
vulnerabilities, [SECURITY.md](SECURITY.md). Please never attach unpublished manuscripts or publisher
PDFs to issues; use open-access papers to reproduce problems.

## Licence

[Apache-2.0](LICENSE). Dependencies are under licences compatible with Apache-2.0 (MIT, BSD, Apache-2.0, ISC, MPL-2.0, Unicode-3.0): python-docx,
pypdfium2 (PDFium), pypdf, RapidFuzz, snowballstemmer, httpx, Jinja2, Pydantic, PyYAML, Typer, NumPy,
and Tauri for the desktop shell. Retraction data comes from Crossref (Retraction Watch database) and
Europe PMC at run time; nothing from those services is redistributed here.
