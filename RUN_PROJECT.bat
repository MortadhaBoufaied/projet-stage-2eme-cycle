@echo off
cd /d "%~dp0"
if not exist .venv (
  echo Creating the Python environment ^(first run only^)...
  python -m venv .venv
  .venv\Scripts\python -m pip install --upgrade pip
  .venv\Scripts\python -m pip install -r requirements.txt
)
if not exist .env copy .env.example .env
echo Training the agents if no active model exists yet ^(first run: about 3 minutes^)...
.venv\Scripts\python -m src.api.cli seed-demo
echo Open http://127.0.0.1:8000
.venv\Scripts\python -m uvicorn src.api.main:app --host 127.0.0.1 --port 8000
