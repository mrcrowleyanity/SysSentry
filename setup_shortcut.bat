@echo off
REM ==========================================================================
REM SysSentry AI - Create "Run as Administrator" Desktop Shortcut
REM
REM Double-click this file ONCE to create a desktop shortcut named
REM "SysSentry AI" that always launches with Administrator rights (one UAC
REM prompt per launch). After that, you can ignore this file and just
REM double-click the shortcut on your desktop.
REM
REM Implementation notes
REM   * Writes a small PowerShell script to %TEMP% and invokes it.
REM     This avoids the caret/quote escaping minefield of inlining PS in BAT.
REM   * Resolves the real Desktop via [Environment]::GetFolderPath("Desktop")
REM     so it works on OneDrive-redirected desktops, not just
REM     %USERPROFILE%\Desktop.
REM   * Sets the "Run as Administrator" flag by flipping byte 0x15 in the .lnk
REM     (bit 0x20). This is the documented post-create trick because the
REM     WScript.Shell COM object can't set the flag directly.
REM ==========================================================================

setlocal
set "SCRIPT_DIR=%~dp0"
set "TARGET=%SCRIPT_DIR%start_all.bat"
set "PS1=%TEMP%\syssentry_make_shortcut.ps1"

echo Creating "SysSentry AI" desktop shortcut...
echo Target: %TARGET%

REM Build the helper script line by line to avoid caret-escaping hell.
> "%PS1%" echo $ErrorActionPreference = 'Stop'
>>"%PS1%" echo $desktop = [Environment]::GetFolderPath('Desktop')
>>"%PS1%" echo if (-not (Test-Path $desktop)) { New-Item -ItemType Directory -Path $desktop ^| Out-Null }
>>"%PS1%" echo $shortcut = Join-Path $desktop 'SysSentry AI.lnk'
>>"%PS1%" echo $wshell = New-Object -ComObject WScript.Shell
>>"%PS1%" echo $s = $wshell.CreateShortcut($shortcut)
>>"%PS1%" echo $s.TargetPath = '%TARGET%'
>>"%PS1%" echo $s.WorkingDirectory = '%SCRIPT_DIR%'
>>"%PS1%" echo $s.WindowStyle = 1
>>"%PS1%" echo $s.IconLocation = "$env:SystemRoot\System32\shell32.dll,13"
>>"%PS1%" echo $s.Description = 'SysSentry AI - Windows Diagnostic Console'
>>"%PS1%" echo $s.Save()
>>"%PS1%" echo $bytes = [IO.File]::ReadAllBytes($shortcut)
>>"%PS1%" echo $bytes[0x15] = $bytes[0x15] -bor 0x20
>>"%PS1%" echo [IO.File]::WriteAllBytes($shortcut, $bytes)
>>"%PS1%" echo Write-Host ("Shortcut created: " + $shortcut)
>>"%PS1%" echo Write-Host 'Run-as-Administrator flag set.'

powershell -NoProfile -ExecutionPolicy Bypass -File "%PS1%"
set "PS_EXIT=%ERRORLEVEL%"
del "%PS1%" >nul 2>&1

if not "%PS_EXIT%"=="0" (
    echo.
    echo Failed to create the shortcut ^(PowerShell exit code %PS_EXIT%^).
    echo You can still launch SysSentry by right-clicking start_all.bat and
    echo choosing "Run as administrator".
    pause
    exit /b 1
)

echo.
echo Done. A "SysSentry AI" shortcut is on your desktop and is configured
echo to always Run as Administrator ^(one UAC prompt per launch^).
echo.
pause
endlocal
