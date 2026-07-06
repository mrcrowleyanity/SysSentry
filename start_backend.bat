@echo off
REM SysSentry AI — Local Backend Launcher
REM Installs dependencies into the user's Python and starts FastAPI on localhost:8000.
REM Data lives in a single SQLite file (backend\syssentry.db) — no database server.

setlocal
cd /d "%~dp0backend"

if not exist ".env" (
    if exist ".env.example" (
        echo [SysSentry] No .env found — copying .env.example to .env. Edit it to add your API keys.
        copy ".env.example" ".env"
    ) else (
        echo [SysSentry] WARNING: backend\.env is missing.
    )
)

echo.
echo [SysSentry] Starting FastAPI backend on http://localhost:8000 ...
echo [SysSentry] Press Ctrl+C to stop.
echo.
python -m pip install -r requirements-local.txt
python -m uvicorn server:app --host 0.0.0.0 --port 8000 --reload
