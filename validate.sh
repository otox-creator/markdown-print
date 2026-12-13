#!/usr/bin/env bash
source "$(dirname "$0")/bootstrap.sh"
exec "$root/.venv/bin/mdprint-validate" "$@"
