@echo off
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0botctl.ps1" status
echo.
pause
