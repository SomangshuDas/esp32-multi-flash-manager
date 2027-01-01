#!/usr/bin/env bash
# make_icns.sh
# ============
# Generates resources/icons/app_icon.icns from the master SVG, for the
# macOS .app bundle icon. A pre-generated copy is committed to the repo, so
# this only needs to run when app_icon.svg changes (or if the .icns is ever
# missing; CI and build_dmg.sh both fall back to it). Requires macOS
# (iconutil + sips, both built in). If `rsvg-convert` (brew install
# librsvg) is available it is used to rasterize the SVG, because sips cannot
# reliably read SVG on every macOS version; otherwise sips is tried directly.
# Fails loudly if the .icns cannot be produced.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
SVG_SOURCE="$REPO_ROOT/resources/icons/app_icon.svg"
ICNS_OUTPUT="$REPO_ROOT/resources/icons/app_icon.icns"
ICONSET_DIR="$(mktemp -d)/icon.iconset"

if [[ "$(uname)" != "Darwin" ]]; then
    echo "make_icns.sh must be run on macOS (needs sips + iconutil)." >&2
    exit 1
fi

mkdir -p "$ICONSET_DIR"

echo "==> Rasterizing $SVG_SOURCE at each required size"
rasterize() {
    local px="$1" out="$2"
    if command -v rsvg-convert >/dev/null 2>&1; then
        rsvg-convert -w "$px" -h "$px" "$SVG_SOURCE" -o "$out"
    else
        sips -z "$px" "$px" -s format png "$SVG_SOURCE" --out "$out" >/dev/null
    fi
}
for size in 16 32 128 256 512; do
    rasterize "$size" "$ICONSET_DIR/icon_${size}x${size}.png"
    rasterize "$((size * 2))" "$ICONSET_DIR/icon_${size}x${size}@2x.png"
done

echo "==> Building .icns"
iconutil -c icns "$ICONSET_DIR" -o "$ICNS_OUTPUT"
rm -rf "$(dirname "$ICONSET_DIR")"

if [[ ! -s "$ICNS_OUTPUT" ]] || [[ "$(head -c 4 "$ICNS_OUTPUT")" != "icns" ]]; then
    echo "Failed to produce a valid $ICNS_OUTPUT" >&2
    exit 1
fi

echo "==> Wrote $ICNS_OUTPUT"
