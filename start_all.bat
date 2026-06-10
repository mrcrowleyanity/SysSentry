@echo off
REM SysSentry AI — Launch everything at once (backend + frontend + helper agent)
REM Each component opens in its own console window so you can see logs separately.

cd /d "%~dp0"

echo [SysSentry] Launching backend...
start "SysSentry Backend"      cmd /k "%~dp0start_backend.bat"
timeout /t 3 /nobreak >nul

echo [SysSentry] Launching frontend...
start "SysSentry Frontend"     cmd /k "%~dp0start_frontend.bat"
timeout /t 3 /nobreak >nul

echo [SysSentry] Launching helper agent...
start "SysSentry Helper Agent" cmd /k "%~dp0start_helper_agent.bat"

echo.
echo [SysSentry] All three components launched in separate windows.
echo [SysSentry] Open http://localhost:3000 in your browser once frontend finishes booting.
echo.
pause
