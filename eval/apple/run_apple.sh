#!/usr/bin/env bash
# Score Apple's on-device model (via eval/apple/afm-server) on the injected eval paper, like eval/run_llama.sh.
# Usage: eval/apple/run_apple.sh <tag>
#   EMBED=bge-m3 (default: llama-server with bge-m3) | apple (NLContextualEmbedding via the bridge) | none
#   TIER=medium  PARALLEL=2  AFM_GUARDRAILS=default|permissive
set -uo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
PY="$ROOT/engine/.venv/bin/python"
CLI="$ROOT/engine/.venv/bin/onyourbox-review"
D="$ROOT/eval/data/PMC11646158"
REF="${REF:-$ROOT/eval/runs/ref-gemma26b-current/run.json}"
TIER="${TIER:-medium}"
PAR="${PARALLEL:-2}"
EMBED="${EMBED:-bge-m3}"
TAG="${1:-run}"
EMBED_GGUF="${EMBED_GGUF:-$HOME/.lmstudio/models/gpustack/bge-m3-GGUF/bge-m3-Q8_0.gguf}"
HOME_DIR="$(mktemp -d)"
trap 'kill $(jobs -p) 2>/dev/null; rm -rf "$HOME_DIR"' EXIT

wait_up() { for _ in $(seq 120); do curl -sf "http://127.0.0.1:$1/health" >/dev/null && return 0; sleep 1; done; return 1; }

[ -x "$ROOT/eval/apple/afm-server" ] || swiftc -parse-as-library -O "$ROOT/eval/apple/afm-server.swift" -o "$ROOT/eval/apple/afm-server"
PORT=8093 "$ROOT/eval/apple/afm-server" >"$HOME_DIR/afm.log" 2>&1 &
wait_up 8093 || { echo "afm-server failed"; cat "$HOME_DIR/afm.log"; exit 1; }
head -1 "$HOME_DIR/afm.log"

case "$EMBED" in
  bge-m3)
    llama-server -m "$EMBED_GGUF" --embeddings --port 8092 --host 127.0.0.1 -a bge-m3 -c 8192 -ub 8192 -b 8192 \
      >"$HOME_DIR/embed.log" 2>&1 &
    wait_up 8092 || { echo "embedding server failed"; exit 1; }
    EURL="http://127.0.0.1:8092/v1"; EMODEL="bge-m3" ;;
  apple) EURL=""; EMODEL="apple-nlembed" ;;
  none) EURL=""; EMODEL="" ;;
esac

cat >"$HOME_DIR/llm.yaml" <<YAML
source: server
base_url: http://127.0.0.1:8093/v1
embed_base_url: '$EURL'
model: apple-fm
embed_model: '$EMODEL'
tier: $TIER
temperature: 0.0
seed: 7
parallel: $PAR
timeout: 600.0
context_tokens: 8192
YAML

out="$ROOT/eval/runs/apple-$TAG"
echo "### apple-fm  tier=$TIER parallel=$PAR embed=$EMBED guardrails=${AFM_GUARDRAILS:-default}  ($(date +%H:%M))"
ONYOURBOX_REVIEW_HOME="$HOME_DIR" /usr/bin/time -p "$CLI" check "$D/paper-injected.docx" -s "$D/sources-injected" \
    --profile medical-narrative-review --fetch-missing --library "$ROOT/eval/data/library" -o "$out" 2>&1 \
    | grep -E "^(Similarity|Findings|AI:|WARNING|real)" | head -8
echo "bridge stats: $(curl -s localhost:8093/stats)"
grep -E '^\[' "$HOME_DIR/afm.log" | sort | uniq -c | sort -rn | head -20 > "$out/afm-errors.txt"
cp "$HOME_DIR/afm.log" "$out/afm.log"
"$PY" "$ROOT/eval/score.py" "$D/truth.json" "$out/run.json" "$ROOT/eval/runs/docx-clean/run.json" | grep -E "^(FAIL|L1|L3|L4)"
"$PY" "$ROOT/eval/compare_models.py" "$REF" "$out/run.json" | tail -n +3
