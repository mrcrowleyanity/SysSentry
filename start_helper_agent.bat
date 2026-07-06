@echo off
REM SysSentry AI — Local Helper Agent Launcher
REM Reads Windows Event Logs via win32evtlog and posts them to your local backend.

setlocal
cd /d "%~dp0helper_agent"

REM Check pywin32 is installed
python -c "import win32evtlog" 2>nul
if errorlevel 1 (
    echo [SysSentry] First-time setup: installing helper-agent dependencies...
    pip install pywin32 psutil wmi requests || goto :err
)

if "%SYSSENTRY_URL%"=="" set SYSSENTRY_URL=http://localhost:8000

echo.
echo [SysSentry] Helper agent pointing at %SYSSENTRY_URL%
echo [SysSentry] Press Ctrl+C to stop.
echo.
python syssentry_agent.py
goto :eof

:err
echo.
echo [SysSentry] Setup failed. See errors above.
pause
exit /b 1
