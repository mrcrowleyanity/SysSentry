@echo off
REM ==========================================================================
REM SysSentry AI - Create "Run as Administrator" Desktop Shortcut
REM
REM Double-click this file ONCE to create a desktop shortcut that always
REM launches SysSentry elevated (one UAC prompt per launch). After that,
REM you can ignore this file - just double-click the shortcut on your desktop.
REM ==========================================================================

setlocal
set "SCRIPT_DIR=%~dp0"
set "TARGET=%SCRIPT_DIR%start_all.bat"
set "SHORTCUT=%USERPROFILE%\Desktop\SysSentry AI.lnk"

echo Creating desktop shortcut: %SHORTCUT%
echo Target: %TARGET%

REM Generate the .lnk via a tiny PowerShell snippet (built-in on Windows).
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$s = (New-Object -ComObject WScript.Shell).CreateShortcut('%SHORTCUT%'); ^
   $s.TargetPath = '%TARGET%'; ^
   $s.WorkingDirectory = '%SCRIPT_DIR%'; ^
   $s.WindowStyle = 1; ^
   $s.IconLocation = '%SystemRoot%\System32\shell32.dll,13'; ^
   $s.Description = 'SysSentry AI — Windows Diagnostic Console'; ^
   $s.Save(); ^
   # Force the 'Run as Administrator' flag (byte 21, bit 0x20). ^
   $b = [IO.File]::ReadAllBytes('%SHORTCUT%'); ^
   $b[21] = $b[21] -bor 0x20; ^
   [IO.File]::WriteAllBytes('%SHORTCUT%', $b);"

if errorlevel 1 (
    echo.
    echo Failed to create shortcut. You can still launch SysSentry by
    echo right-clicking start_all.bat and choosing "Run as administrator".
    pause
    exit /b 1
)

echo.
echo Done. A shortcut named "SysSentry AI" is now on your desktop and is
echo configured to always run as Administrator (one UAC prompt per launch).
echo.
pause
endlocal
