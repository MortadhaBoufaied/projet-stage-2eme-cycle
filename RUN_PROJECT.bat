@echo off
cd /d "%~dp0"
if not exist .venv (
  python -m venv .venv
  .venv\Scripts\python -m pip install -r requirements.txt
)
if not exist .env copy .env.example .env
.venv\Scripts\python -m uvicorn src.api.main:app --host 127.0.0.1 --port 8000
