#!/usr/bin/env bash
# FIELD CRM PROTOTYPE - local only (127.0.0.1). Ctrl+C to stop.
# Uses python3 from PATH; set PYTHON to use another interpreter. Port: FIELD_CRM_PORT (default 8765).
set -e
cd "$(dirname "$0")"
PY="${PYTHON:-python3}"
PORT="${FIELD_CRM_PORT:-8765}"
[ -f crm.db ] || "$PY" -X utf8 sample_data.py
echo "Open http://127.0.0.1:$PORT/ in a browser on this machine."
exec "$PY" -X utf8 server.py --port "$PORT"
