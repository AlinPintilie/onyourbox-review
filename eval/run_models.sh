#!/usr/bin/env bash
# Review the injected eval paper with each local model in turn, then score and compare with a reference run.
# Usage: eval/run_models.sh <lms model key> [...]   (needs LM Studio's `lms` and a prior eval/run_eval.sh)
set -uo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="$ROOT/engine/.venv/bin/python"
CLI="$ROOT/engine/.venv/bin/onyourbox-review"
D="$ROOT/eval/data/PMC11646158"
REF="${REF:-$ROOT/eval/runs/docx-injected/run.json}"
URL="${LLM_URL:-http://localhost:1235/v1}"
TIER="${TIER:-medium}"
PAR="${PARALLEL:-4}"
EMBED="${EMBED:-text-embedding-bge-m3}"
TAG="${TAG:-}"

for key in "$@"; do
  name="$(basename "$key")"
  out="$ROOT/eval/runs/model-$name-$TIER$TAG"
  echo "### $key  ($(date +%H:%M))"
  lms unload cand >/dev/null 2>&1
  lms load "$key" -y --identifier cand --context-length $((8192 * PAR)) --parallel "$PAR" --gpu max || { echo "load failed"; continue; }
  lms ps 2>/dev/null | grep -E "cand" || true
  /usr/bin/time -p "$CLI" check "$D/paper-injected.docx" -s "$D/sources-injected" --profile medical-narrative-review \
      --fetch-missing --library "$ROOT/eval/data/library" --llm-url "$URL" --model cand --embed-model "$EMBED" --tier "$TIER" \
      --parallel "$PAR" --no-cache -o "$out" 2>&1 | grep -vE "Checking reference|Fetching" | tail -12
  "$PY" "$ROOT/eval/score.py" "$D/truth.json" "$out/run.json" "$ROOT/eval/runs/docx-clean/run.json" | grep -E "^(FAIL|L3|L4)"
  "$PY" "$ROOT/eval/compare_models.py" "$REF" "$out/run.json" | tail -n +3
done
lms unload cand >/dev/null 2>&1
