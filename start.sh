#!/usr/bin/env bash
source "$(dirname "$0")/bootstrap.sh"
if [[ $# == 0 ]]; then set -- "$root/examples/lorem-ipsum.md"; fi
exec "$root/.venv/bin/mdprint" "$@"
