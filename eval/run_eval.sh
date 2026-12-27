#!/usr/bin/env bash
# End-to-end evaluation on an open-access PMC narrative review.
# Downloads the paper (PMC open-data bucket), builds a DOCX, reviews the clean paper, injects known
# problems, reviews again and scores the result. Needs network (privacy level 1) on the first run.
set -euo pipefail

PMCID="${1:-PMC11646158}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="$ROOT/engine/.venv/bin/python"
CLI="$ROOT/engine/.venv/bin/onyourbox-review"
D="$ROOT/eval/data/$PMCID"
LIB="$ROOT/eval/data/library"
BUCKET="https://pmc-oa-opendata.s3.amazonaws.com"
EXTRA="PMC9548122"  # an open-access article NOT cited by the test paper

mkdir -p "$D/sources" "$D/sources-injected" "$ROOT/eval/runs"
[ -f "$D/paper.xml" ] || curl -sSf -o "$D/paper.xml" "$BUCKET/$PMCID.1/$PMCID.1.xml"
[ -f "$D/paper.pdf" ] || curl -sSf -o "$D/paper.pdf" "$BUCKET/$PMCID.1/$PMCID.1.pdf"
[ -f "$D/sources-injected/$EXTRA.pdf" ] || curl -sSf -o "$D/sources-injected/$EXTRA.pdf" "$BUCKET/$EXTRA.1/$EXTRA.1.pdf"

"$PY" "$ROOT/eval/jats_to_docx.py" "$D/paper.xml" "$D/paper.docx"
common=(--profile medical-narrative-review --fetch-missing --library "$LIB")
# AI layers run when an LLM is configured (`onyourbox-review llm setup`); NO_AI=1 forces deterministic only
ai=()
[ "${NO_AI:-0}" = "1" ] && ai=(--no-ai)
"$CLI" check "$D/paper.pdf" -s "$D/sources" "${common[@]}" --no-ai -o "$ROOT/eval/runs/pdf-clean"
"$CLI" check "$D/paper.docx" -s "$D/sources" "${common[@]}" ${ai[@]+"${ai[@]}"} -o "$ROOT/eval/runs/docx-clean"
# The AI problems are injected into claims an earlier AI run judged "supported". Keep that run as a fixed baseline, so
# a --no-ai run does not silently rebuild the paper without them and every model is scored on the same text.
has_claims() { "$PY" -c 'import json,sys; sys.exit(not (json.load(open(sys.argv[1])).get("ai") or {}).get("claims"))' "$1"; }
BASE="$D/ai-baseline.json"
if [ ! -f "$BASE" ]; then
  if has_claims "$ROOT/eval/runs/docx-clean/run.json"; then cp "$ROOT/eval/runs/docx-clean/run.json" "$BASE"
  else echo "WARNING: no AI baseline: the test paper gets no AI problems; do not score models on it" >&2
       BASE="$ROOT/eval/runs/docx-clean/run.json"; fi
fi
"$PY" "$ROOT/eval/inject.py" "$D/paper.docx" "$BASE" "$LIB" \
      "$D/paper-injected.docx" "$D/truth.json" "$D/sources-injected/$EXTRA.pdf"
"$CLI" check "$D/paper-injected.docx" -s "$D/sources-injected" "${common[@]}" ${ai[@]+"${ai[@]}"} -o "$ROOT/eval/runs/docx-injected"
"$PY" "$ROOT/eval/score.py" "$D/truth.json" "$ROOT/eval/runs/docx-injected/run.json" "$ROOT/eval/runs/docx-clean/run.json"
