#!/usr/bin/env bash
# Like run_models.sh, but serves each model with llama.cpp's llama-server (the runtime the app will bundle).
# Usage: eval/run_llama.sh <chat .gguf> [...]   (EMBED_GGUF: embedding model, default bge-m3 Q8 from LM Studio)
set -uo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="$ROOT/engine/.venv/bin/python"
CLI="$ROOT/engine/.venv/bin/onyourbox-review"
D="$ROOT/eval/data/PMC11646158"
REF="${REF:-$ROOT/eval/runs/ref-gemma26b-current/run.json}"
TIER="${TIER:-medium}"
PAR="${PARALLEL:-4}"
EMBED_GGUF="${EMBED_GGUF:-$HOME/.lmstudio/models/gpustack/bge-m3-GGUF/bge-m3-Q8_0.gguf}"
HOME_DIR="$(mktemp -d)"
trap 'kill $(jobs -p) 2>/dev/null; rm -rf "$HOME_DIR"' EXIT

wait_up() { for _ in $(seq 120); do curl -sf "http://127.0.0.1:$1/health" >/dev/null && return 0; sleep 1; done; return 1; }

llama-server -m "$EMBED_GGUF" --embeddings --port 8092 --host 127.0.0.1 -a bge-m3 -c 8192 -ub 8192 -b 8192 \
  >"$HOME_DIR/embed.log" 2>&1 &
wait_up 8092 || { echo "embedding server failed"; tail "$HOME_DIR/embed.log"; exit 1; }
cat >"$HOME_DIR/llm.yaml" <<EOF
base_url: http://127.0.0.1:8091/v1
embed_base_url: http://127.0.0.1:8092/v1
model: cand
embed_model: bge-m3
tier: $TIER
temperature: 0.0
seed: 7
parallel: $PAR
timeout: 600.0
context_tokens: 8192
EOF

for gguf in "$@"; do
  name="$(basename "$gguf" .gguf)"
  out="$ROOT/eval/runs/llama-$name-$TIER"
  echo "### $name  ($(date +%H:%M))"
  llama-server -m "$gguf" --port 8091 --host 127.0.0.1 -a cand -c $((8192 * PAR)) -np "$PAR" -ngl 99 \
    --reasoning off >"$HOME_DIR/chat.log" 2>&1 &
  pid=$!
  wait_up 8091 || { echo "chat server failed"; tail "$HOME_DIR/chat.log"; kill $pid; continue; }
  ps -o rss= -p $pid | awk '{printf "server RSS after load: %.1f GB\n", $1/1048576}'
  ONYOURBOX_REVIEW_HOME="$HOME_DIR" /usr/bin/time -l "$CLI" check "$D/paper-injected.docx" -s "$D/sources-injected" \
      --profile medical-narrative-review --fetch-missing --library "$ROOT/eval/data/library" -o "$out" 2>&1 \
      | grep -E "^(Similarity|Findings|AI:|WARNING|real)|maximum resident" | head -8
  ps -o rss= -p $pid | awk '{printf "server RSS after run: %.1f GB\n", $1/1048576}'
  kill $pid; wait $pid 2>/dev/null
  "$PY" "$ROOT/eval/score.py" "$D/truth.json" "$out/run.json" "$ROOT/eval/runs/docx-clean/run.json" | grep -E "^(FAIL|L3|L4)"
  "$PY" "$ROOT/eval/compare_models.py" "$REF" "$out/run.json" | tail -n +3
done
