#!/usr/bin/env bash
# Run the CodeAtlas demo, then start the web app on it.  Usage: scripts/demo.sh [--with-users]
set -euo pipefail
cd "$(dirname "$0")/.."
export CODEATLAS_HOME="${CODEATLAS_HOME:-.codeatlas-demo}"
python scripts/demo.py "$@"
echo
echo "Starting the web app on http://127.0.0.1:8765 (Ctrl+C to stop)"
exec codeatlas serve
