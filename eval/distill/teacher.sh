#!/usr/bin/env bash
# Step 1 of DESIGN §17g: review open-access papers with the teacher model and record every AI call
# (prompt, schema, answer) as training material for a small model.
# Usage: eval/distill/teacher.sh [PMC id ...]   (default: every paper in eval/data/citations/)
#   TEACHER_ID: a model the LM Studio server already serves (default gemma4-local, the reference run's
#   Gemma 4 26B-A4B MLX 8-bit, possibly on another Mac through LM Link); if it is not listed, TEACHER (an LM Studio
#   model key, default google/gemma-4-26b-a4b-qat) is loaded locally as "teacher".  PARALLEL=3  TIER=medium
# Resumable: finished papers are skipped; an interrupted paper is redone from the answer cache.
# Never point it at private manuscripts (Test/): what is captured ends up in shipped model weights.
set -uo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
CLI="$ROOT/engine/.venv/bin/onyourbox-review"
LMS="${LMS:-$HOME/.lmstudio/bin/lms}"
TEACHER="${TEACHER:-google/gemma-4-26b-a4b-qat}"
PAR="${PARALLEL:-3}"
TEACHER_ID="${TEACHER_ID:-gemma4-local}"
TIER="${TIER:-medium}"
PORT="${LMS_PORT:-1235}"
D="$ROOT/eval/data/distill"
HOLDOUT="PMC11646158"  # the evaluation paper: never in training data
mkdir -p "$D/home" "$D/capture" "$D/runs" "$D/library"

"$LMS" server start --port "$PORT" >/dev/null 2>&1 || true
if ! curl -sf "http://localhost:$PORT/v1/models" | grep -q "\"$TEACHER_ID\""; then
  "$LMS" load "$TEACHER" -y --identifier teacher --context-length $((8192 * PAR)) --parallel "$PAR" --gpu max || exit 1
  TEACHER_ID=teacher
fi
echo "teacher: $TEACHER_ID ($(curl -s "http://localhost:$PORT/api/v0/models/$TEACHER_ID" | tr -d '\n ' | grep -oE '"(arch|quantization|compatibility_type)":"[^"]*"' | tr '\n' ' '))"
curl -sf "http://localhost:$PORT/v1/models" | grep -q text-embedding-bge-m3 || "$LMS" load text-embedding-bge-m3 -y || exit 1

cat >"$D/home/llm.yaml" <<YAML
source: server
base_url: http://localhost:$PORT/v1
model: $TEACHER_ID
embed_model: text-embedding-bge-m3
embed_base_url: ''
tier: $TIER
temperature: 0.0
seed: 7
parallel: $PAR
timeout: 600.0
context_tokens: 8192
YAML

ids=("$@")
[ ${#ids[@]} -eq 0 ] && ids=($(ls "$ROOT/eval/data/citations"))
for id in "${ids[@]}"; do
  [ "$id" = "$HOLDOUT" ] && continue
  paper="$ROOT/eval/data/citations/$id/paper.docx"
  [ -f "$paper" ] || paper="$ROOT/eval/data/citations/$id/paper.pdf"
  out="$D/runs/$id"
  if [ -f "$out/run.json" ] && [ -f "$D/capture/$id.jsonl" ]; then echo "skip $id"; continue; fi
  rm -f "$D/capture/$id.jsonl" "$D/capture/$id.jsonl.part"
  echo "### $id  ($(date +%H:%M))"
  ONYOURBOX_REVIEW_HOME="$D/home" ONYOURBOX_REVIEW_CAPTURE="$D/capture/$id.jsonl.part" ONYOURBOX_REVIEW_CAPTURE_TAG="$id" \
    /usr/bin/time -p "$CLI" check "$paper" --fetch-missing --library "$D/library" -o "$out" 2>&1 \
    | grep -E "^(Similarity|Findings|AI:|WARNING|real)" | head -6
  if [ -f "$out/run.json" ]; then mv "$D/capture/$id.jsonl.part" "$D/capture/$id.jsonl"; else rm -f "$D/capture/$id.jsonl.part"; fi
  echo "  captured: $(wc -l < "$D/capture/$id.jsonl" 2>/dev/null || echo 0) calls"
done
