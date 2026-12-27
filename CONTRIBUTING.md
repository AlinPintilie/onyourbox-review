# Contributing

Thanks for helping. Bug reports, parser fixes, new paper-type profiles and translations of the
prompts are all welcome.

## Set up

```bash
cd engine
python3.12 -m venv .venv
.venv/bin/pip install -e '.[dev]'
.venv/bin/python -m pytest
```

For the optional browser tests, install Playwright in the development environment
with `.venv/bin/python -m pip install playwright`, then set `REVIEW_BROWSER` to the
path of a Chromium executable before running pytest. The tests use a temporary local
server and generated documents. Keep browser paths and test output outside Git.

The desktop shell (`app/`) needs Rust and Node; see the README. The engine and its browser UI
(`onyourbox-review serve --open`) work without it.

## Ground rules

- **Never commit real manuscripts, reviews or publisher PDFs.** Put local test material in `Test/` or
  `test-data/` (both ignored). Tests build their own small documents; the evaluation downloads
  open-access papers from PubMed Central (`eval/run_eval.sh`).
- **Never commit personal data or secrets**: names, e-mail addresses, API keys, LLM server addresses,
  paths from your machine. Run `git diff --cached` before every commit.
- **Keep the engine local-first.** Network access goes through `fetch/http.py` and respects the
  privacy level. The paper's text must never be sent to an online service.
- **Evidence first.** A finding needs evidence the user can check (a span in the paper, a passage in a
  source). AI output is verified before it is shown and can never raise the similarity score.
- **Determinism.** The same input and configuration give the same report. If you change a prompt,
  bump its `version` so cached answers are not reused.
- Add a test for every bug you fix, and keep `pytest` green.
- New dependencies must have a licence compatible with Apache-2.0 (MIT, BSD, Apache, ISC, PSF, MPL-2.0, Unicode).
  GPL/AGPL libraries cannot be added.

## Adding a paper type

Profiles live in `engine/src/review_engine/profiles/*.yaml`: required sections and mentions
(regular expressions), severity overrides and an optional `reviewer_focus` sentence passed to the
AI reviewer. Copy an existing profile and add a test that loads it.

## Pull requests

Describe what changed and why, and how you checked it (tests, a run on an open-access paper).
By contributing you agree that your contribution is licensed under Apache-2.0 (see `LICENSE`, section 5).

Please follow the [Code of Conduct](CODE_OF_CONDUCT.md).
