#!/usr/bin/env sh
set -e
cd "$(dirname "$0")"
[ -d .venv ] || { python3 -m venv .venv && .venv/bin/pip install -r requirements.txt; }
[ -f .env ] || cp .env.example .env
exec .venv/bin/uvicorn src.api.main:app --host 127.0.0.1 --port 8000 "$@"
