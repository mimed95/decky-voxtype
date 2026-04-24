#!/usr/bin/env bash
# Package a Decky-installable zip for decky-voxtype.
#
# Assembles the plugin directory per the Decky distribution layout,
# fetching the voxtype binaries declared in package.json#remote_binary
# and verifying their sha256. Produces <out>/decky-voxtype-v<version>.zip.
#
# Usage:
#   scripts/pack.sh <output-dir>
#
# Assumes `pnpm run build` has already produced dist/index.js.

set -euo pipefail

OUT_DIR="${1:-dist-pkg}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

if ! command -v jq >/dev/null 2>&1; then
  echo "error: jq is required (parses package.json)" >&2
  exit 1
fi

if [[ ! -f dist/index.js ]]; then
  echo "error: dist/index.js not found — run 'pnpm run build' first" >&2
  exit 1
fi

VERSION=$(jq -r '.version' package.json)
PLUGIN_DIR_NAME=$(jq -r '.name' plugin.json)

mkdir -p bin

# Fetch each remote_binary entry, verify sha256, place in bin/.
COUNT=$(jq '.remote_binary | length' package.json)
for i in $(seq 0 $((COUNT - 1))); do
  name=$(jq -r ".remote_binary[$i].name" package.json)
  url=$(jq -r ".remote_binary[$i].url" package.json)
  want=$(jq -r ".remote_binary[$i].sha256hash" package.json)
  dest="bin/${name}"

  if [[ -f "$dest" ]]; then
    have=$(sha256sum "$dest" | awk '{print $1}')
    if [[ "$have" == "$want" ]]; then
      echo "bin/$name: sha256 match, skip download"
      chmod +x "$dest"
      continue
    fi
    echo "bin/$name: sha256 mismatch, re-downloading"
  fi

  echo "Downloading $name from $url"
  curl -L --fail --silent --show-error -o "$dest" "$url"
  have=$(sha256sum "$dest" | awk '{print $1}')
  if [[ "$have" != "$want" ]]; then
    echo "error: sha256 mismatch for $name" >&2
    echo "  expected: $want" >&2
    echo "  got:      $have" >&2
    exit 1
  fi
  chmod +x "$dest"
done

# Stage distribution layout.
STAGE="$(mktemp -d)"
trap "rm -rf '$STAGE'" EXIT
PLUGIN_DIR="$STAGE/$PLUGIN_DIR_NAME"
mkdir -p "$PLUGIN_DIR/dist" "$PLUGIN_DIR/bin" "$PLUGIN_DIR/defaults" "$PLUGIN_DIR/assets" "$PLUGIN_DIR/py_modules"

cp dist/*.js "$PLUGIN_DIR/dist/"
cp bin/voxtype bin/voxtype-vulkan "$PLUGIN_DIR/bin/"
cp defaults/config.toml "$PLUGIN_DIR/defaults/"
cp -r assets/. "$PLUGIN_DIR/assets/"
[[ -d py_modules ]] && cp -r py_modules/. "$PLUGIN_DIR/py_modules/" 2>/dev/null || true
cp main.py package.json plugin.json decky.pyi README.md LICENSE "$PLUGIN_DIR/"

# Zip. Resolve OUT_DIR to an absolute path first so the subshell cd into
# $STAGE doesn't break zip's output path resolution.
mkdir -p "$OUT_DIR"
OUT_DIR="$(cd "$OUT_DIR" && pwd)"
OUT_ZIP="$OUT_DIR/${PLUGIN_DIR_NAME}-v${VERSION}.zip"
rm -f "$OUT_ZIP"
(cd "$STAGE" && zip -r "$OUT_ZIP" "$PLUGIN_DIR_NAME" >/dev/null)

echo "Built $OUT_ZIP"
ls -lh "$OUT_ZIP"
