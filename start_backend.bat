@echo off
REM SysSentry AI — Local Backend Launcher
REM Activates the virtual environment and starts FastAPI on localhost:8001.

setlocal
cd /d "%~dp0backend"

if not exist ".venv\Scripts\activate.bat" (
    echo [SysSentry] First-time setup: creating Python virtual environment...
    python -m venv .venv || goto :err
    call .venv\Scripts\activate.bat
    if exist "requirements-local.txt" (
        pip install -r requirements-local.txt || goto :err
    ) else (
        pip install -r requirements.txt || goto :err
    )
) else (
    call .venv\Scripts\activate.bat
)

if not exist ".env" (
    if exist ".env.example" (
        echo [SysSentry] No .env found — copying .env.example to .env. Edit it to add your API keys.
        copy ".env.example" ".env"
    ) else (
        echo [SysSentry] WARNING: backend\.env is missing.
    )
)

echo.
echo [SysSentry] Starting FastAPI backend on http://localhost:8001 ...
echo [SysSentry] Press Ctrl+C to stop.
echo.
python -m uvicorn server:app --host 0.0.0.0 --port 8001 --reload
goto :eof

:err
echo.
echo [SysSentry] Setup failed. See errors above.
pause
exit /b 1
