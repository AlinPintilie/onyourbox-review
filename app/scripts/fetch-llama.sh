#!/usr/bin/env bash
# Put llama.cpp's llama-server (MIT) into src-tauri/resources/llama/, to be bundled with the app.
#
# Downloads one pinned official release from github.com/ggml-org/llama.cpp, checks its sha256 and copies
# llama-server with the libraries it loads (resolved with otool; real files, no symlinks) and the licence.
# The engine finds it at <Resources>/llama/llama-server (review_engine/local/runtime.py).
#
# To update: pick a release at least two weeks old, set LLAMA_BUILD and LLAMA_SHA256 from the release's
# asset list (the API shows the digest), then run the built-in AI check in DESIGN.md §17c again.
set -euo pipefail

LLAMA_BUILD="b12445"  # 2026-11-16
LLAMA_SHA256="44a097f66c5ceadb3eb1b3eccd54c331cf1fa3d93cbb246eda583b1fe0980540"  # macos-arm64.tar.gz

case "$(uname -s)-$(uname -m)" in
  Darwin-arm64) ASSET="llama-${LLAMA_BUILD}-bin-macos-arm64.tar.gz" ;;
  *) echo "fetch-llama.sh: only macOS on Apple silicon is set up so far." >&2; exit 1 ;;
esac

HERE="$(cd "$(dirname "$0")/.." && pwd)"
DEST="$HERE/src-tauri/resources/llama"
STAMP="$DEST/.build"
if [[ -x "$DEST/llama-server" && "$(cat "$STAMP" 2>/dev/null)" == "$LLAMA_BUILD" ]]; then
  echo "llama-server $LLAMA_BUILD already in $DEST"
  exit 0
fi

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
URL="https://github.com/ggml-org/llama.cpp/releases/download/${LLAMA_BUILD}/${ASSET}"
echo "Downloading $URL"
curl -fsSL --retry 3 -o "$TMP/llama.tgz" "$URL"
echo "$LLAMA_SHA256  $TMP/llama.tgz" | shasum -a 256 -c - >/dev/null || { echo "checksum mismatch for $ASSET" >&2; exit 1; }
mkdir "$TMP/x"
tar xzf "$TMP/llama.tgz" -C "$TMP/x"
SRC="$TMP/x/llama-${LLAMA_BUILD}"
[[ -f "$SRC/llama-server" ]] || { echo "llama-server not found in $ASSET" >&2; exit 1; }

rm -rf "$DEST"
mkdir -p "$DEST"
cp "$SRC/llama-server" "$DEST/"
cp "$SRC/LICENSE" "$DEST/LICENSE-llama.cpp.txt"

# the @rpath libraries llama-server needs, transitively (all next to it: rpath is @loader_path)
todo=("$SRC/llama-server")
while ((${#todo[@]})); do
  f="${todo[0]}"; todo=("${todo[@]:1}")
  while read -r lib; do
    name="${lib#@rpath/}"
    if [[ ! -f "$DEST/$name" ]]; then
      cp -L "$SRC/$name" "$DEST/$name"  # -L: the real file under the name the binary asks for
      todo+=("$SRC/$name")
    fi
  done < <(otool -L "$f" | awk '/@rpath\// {print $1}')
done

chmod 755 "$DEST/llama-server"
echo "$LLAMA_BUILD" > "$STAMP"
echo "llama-server $LLAMA_BUILD -> $DEST ($(du -sh "$DEST" | cut -f1))"
