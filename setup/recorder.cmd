@echo off
rem Opens recorder.ps1. Double-click works, because Windows does not run .ps1 files on its own.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0recorder.ps1" %*
echo.
pause
