#!/usr/bin/env bash
# Regenerates the PNG icons in apps/web/public/ from favicon.svg (the brand mark). Needs rsvg-convert and ImageMagick.
# The outputs are committed; rerun this after editing favicon.svg. Deterministic: no timestamps in the PNGs.
set -euo pipefail
cd "$(dirname "$0")/../apps/web/public"

PAPER='#fcfcfc'  # tokens.css --paper; the solid background of the opaque icons
SRC=favicon.svg
PNG_OPTS=(-strip -define png:exclude-chunks=date,time)

# transparent icons: the SVG as is
rsvg-convert -w 32 -h 32 "$SRC" -o favicon-32.png
rsvg-convert -w 192 -h 192 "$SRC" -o icon-192.png
rsvg-convert -w 512 -h 512 "$SRC" -o icon-512.png

# favicon.ico (16/32/48, BMP entries as ImageMagick writes them): for browsers and crawlers that ask for /favicon.ico blindly
ico_dir=$(mktemp -d); trap 'rm -rf "$ico_dir"' EXIT
for n in 16 32 48; do rsvg-convert -w "$n" -h "$n" "$SRC" -o "$ico_dir/$n.png"; done
magick "$ico_dir/16.png" "$ico_dir/32.png" "$ico_dir/48.png" favicon.ico

# opaque icons: the mark centred on paper with margin (mark = <pct>% of the side)
padded() { # padded <size> <mark pct> <out>
  local size=$1 pct=$2 out=$3 mark=$(( $1 * $2 / 100 ))
  rsvg-convert -w "$mark" -h "$mark" "$SRC" |
    magick png:- -background "$PAPER" -gravity center -extent "${size}x${size}" -alpha remove "${PNG_OPTS[@]}" "$out"
}
padded 180 78 apple-touch-icon.png
padded 512 60 icon-512-maskable.png  # inside the 80% maskable safe zone

for f in favicon-32.png icon-192.png icon-512.png; do magick "$f" "${PNG_OPTS[@]}" "PNG32:$f"; done
echo "icons written to apps/web/public/"
