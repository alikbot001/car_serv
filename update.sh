#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

if [ -x ".venv/bin/python" ]; then
    exec .venv/bin/python starvell_updater.py --apply "$@"
else
    exec python3 starvell_updater.py --apply "$@"
fi
