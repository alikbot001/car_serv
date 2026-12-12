#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

if [ -x ".venv/bin/python" ]; then
    exec .venv/bin/python -m cardinal.core.updater --apply "$@"
else
    exec python3 -m cardinal.core.updater --apply "$@"
fi
