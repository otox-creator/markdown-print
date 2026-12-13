#!/usr/bin/env bash
# Capture the actual rendered PDF pages. Requires Poppler and the checkout environment.
set -euo pipefail
cd "$(dirname "$0")/.."
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
mkdir -p docs/previews
input=examples/field-notes.md
renderer=.venv/bin/mdprint
"$renderer" "$input" --engine weasyprint --theme technical --self-contained --toc \
  --css examples/field-notes.css --output "$work/field-notes.pdf" --check
pdftoppm -png -scale-to 1240 "$work/field-notes.pdf" "$work/field-notes"
for theme in classic technical report minimal print; do
  # Include all three rows, stopping before the diagram in each layout.
  case "$theme" in
    classic|minimal) height=450 ;;
    technical) height=410 ;;
    report) height=465 ;;
    print) height=393 ;;
  esac
  "$renderer" "$input" --engine weasyprint --theme "$theme" --self-contained \
    --output "$work/$theme.pdf" --check
  pdftoppm -singlefile -png -r 120 -x 72 -y 80 -W 845 -H "$height" \
    "$work/$theme.pdf" "$work/$theme"
done
cp "$work"/*.png docs/previews/
