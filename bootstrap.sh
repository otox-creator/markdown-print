#!/usr/bin/env bash
# Sourced by the launchers. Never change the caller's working directory.
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export UV_CACHE_DIR="${UV_CACHE_DIR:-$root/.uv-cache}"
export UV_PROJECT_ENVIRONMENT="$root/.venv"
export PLAYWRIGHT_BROWSERS_PATH="${PLAYWRIGHT_BROWSERS_PATH:-$root/.pw-browsers}"
if ! command -v uv >/dev/null 2>&1; then
    echo 'mdprint requires uv for checkout setup (macOS: brew install uv). See README for pip.' >&2
    exit 1
fi
if [[ -n "${PYTHON:-}" ]]; then export UV_PYTHON="$PYTHON"; fi
# Prefer an offline repair, even when the cached package index has expired.
sync_options=(--project "$root" --frozen --all-extras --quiet)
if ! uv sync "${sync_options[@]}" --offline 2>/dev/null; then
    uv sync "${sync_options[@]}"
fi
export MPLCONFIGDIR="${MPLCONFIGDIR:-$root/.validate-cache/matplotlib}"
export XDG_CACHE_HOME="${XDG_CACHE_HOME:-$root/.validate-cache}"
