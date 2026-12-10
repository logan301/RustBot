@echo off
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0botctl.ps1" restart
echo.
pause
