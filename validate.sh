#!/usr/bin/env bash
# mdprint validate starter — venv, validation deps, headless WebKit engine, run.
#
#   ./validate.sh                          # validate every examples/*.md
#   ./validate.sh FILE.md [FILE2.md]       # validate specific files
#   ./validate.sh --json report.json       # machine-readable report
#
# Engine: Playwright's self-contained headless WebKit (Safari's rendering
# engine) — downloaded once into .pw-browsers/ (gitignored, ~80 MB).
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
python -m pip install -r requirements-validate.txt --quiet

# Headless engine, kept inside the repo (no system installs).
export PLAYWRIGHT_BROWSERS_PATH="${PLAYWRIGHT_BROWSERS_PATH:-$PWD/.pw-browsers}"

echo "==> Checking webkit engine"
if ! python - <<'EOF'
from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    b = p.webkit.launch(timeout=40_000)
    b.close()
print("    webkit: ok")
EOF
then
    echo "==> Downloading headless WebKit (~80 MB, one-time)"
    python -m playwright install webkit
fi

echo "==> Running validation"
if [ "$#" -ge 1 ]; then
    python validate.py "$@"
else
    python validate.py --all
fi
