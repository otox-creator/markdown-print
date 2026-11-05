#!/usr/bin/env bash
# mdprint starter — create a venv, install dependencies, and render.
#
#   ./start.sh                          # render the bundled lorem ipsum fixture
#   ./start.sh path/to/file.md          # render a markdown file (anywhere on disk)
#   ./start.sh path/to/file.md --html-only
#   ./start.sh path/to/file.md --pdf-only --out-dir out/
#
set -euo pipefail
cd "$(dirname "$0")"

PYTHON="${PYTHON:-python3}"

echo "==> Setting up virtual environment (.venv)"
if [ ! -d ".venv" ]; then
    "$PYTHON" -m venv .venv
fi
# shellcheck disable=SC1091
source .venv/bin/activate

echo "==> Installing dependencies"
python -m pip install --upgrade pip --quiet
python -m pip install -r requirements.txt --quiet

# WeasyPrint (primary PDF engine) needs the pango system library on macOS.
if command -v brew >/dev/null 2>&1 && ! brew list pango >/dev/null 2>&1; then
    echo ""
    echo "WeasyPrint needs the 'pango' system library for PDF rendering."
    read -r -p "Install it via Homebrew now? [y/N] " answer
    if [[ "$answer" =~ ^[Yy]$ ]]; then
        echo "==> brew install pango"
        brew install pango
    else
        echo "note: PDF output will fall back to xhtml2pdf (lower quality) or fail."
        echo "      You can install pango later with: brew install pango"
    fi
    echo ""
fi

if [ "$#" -ge 1 ]; then
    python mdprint.py "$@"
else
    python mdprint.py examples/lorem-ipsum.md
fi
