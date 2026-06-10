@echo off
REM SysSentry AI — Local Frontend Launcher
REM Installs dependencies on first run and starts the React dashboard.

setlocal
cd /d "%~dp0frontend"

if not exist "node_modules" (
    echo [SysSentry] First-time setup: installing frontend dependencies with yarn...
    where yarn >nul 2>nul
    if errorlevel 1 (
        echo [SysSentry] yarn not found. Install Node.js then run:  npm install -g yarn
        pause
        exit /b 1
    )
    call yarn install || goto :err
)

if not exist ".env" (
    echo REACT_APP_BACKEND_URL=http://localhost:8001> .env
    echo [SysSentry] Created frontend\.env pointing at http://localhost:8001
)

echo.
echo [SysSentry] Starting React dashboard on http://localhost:3000 ...
echo [SysSentry] Press Ctrl+C to stop.
echo.
call yarn start
goto :eof

:err
echo.
echo [SysSentry] Setup failed. See errors above.
pause
exit /b 1
