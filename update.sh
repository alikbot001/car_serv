#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

PY="python3"
if [ -x ".venv/bin/python" ]; then
    PY=".venv/bin/python"
fi

if [ $# -eq 0 ]; then
    exec "$PY" main.py update apply
fi

case "$1" in
    check|apply|--check|--apply)
        exec "$PY" main.py update "$@"
        ;;
    *)
        exec "$PY" main.py update apply "$@"
        ;;
esac
