#!/usr/bin/env bash
# One process tree for hosts that run a single web service: the mock order API
# on localhost, the chat UI on $PORT.
set -e
python3 data/seed_db.py >/dev/null 2>&1 || true
python3 mock_service/server.py --port 8111 &
API_PID=$!
trap 'kill $API_PID 2>/dev/null || true' EXIT
exec python3 web/server.py --host 0.0.0.0 --port "${PORT:-8080}" --base-url http://127.0.0.1:8111
