#!/usr/bin/env sh
set -e
cd "$(dirname "$0")"
[ -d .venv ] || { python3 -m venv .venv && .venv/bin/pip install -r requirements.txt; }
[ -f .env ] || cp .env.example .env
.venv/bin/python -m src.api.cli seed-demo   # trains the agents once; skipped when models are active
echo "Open http://127.0.0.1:8000"
exec .venv/bin/uvicorn src.api.main:app --host 127.0.0.1 --port 8000 "$@"
