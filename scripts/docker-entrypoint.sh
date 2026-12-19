#!/bin/sh
# Container entrypoint. With CODEATLAS_DEMO=1 and an empty workspace, load the demo first.
set -e
if [ "${CODEATLAS_DEMO:-0}" = "1" ] && [ ! -f "$CODEATLAS_HOME/codeatlas.db" ]; then
  python /app/scripts/demo.py --home "$CODEATLAS_HOME" --data /data/demo-data --with-users --quick
fi
if [ "$#" -gt 0 ]; then
  exec codeatlas "$@"
fi
exec codeatlas serve --host 0.0.0.0 --port 8000
