@echo off
cd /d "%~dp0"
title RustBot - install
echo === RustBot installer ===
where py >nul 2>nul && (set "PY=py -3") || (set "PY=python")
%PY% -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" 2>nul
if errorlevel 1 (
  echo Python 3.11 or newer is needed. Get it from https://www.python.org/downloads/
  echo Tick "Add python.exe to PATH" during install, then run this again.
  pause
  exit /b 1
)
if not exist ".venv\Scripts\python.exe" (
  echo Creating the Python environment...
  %PY% -m venv .venv || (echo Failed to create .venv & pause & exit /b 1)
)
echo Installing packages...
".venv\Scripts\python.exe" -m pip install --upgrade pip >nul
".venv\Scripts\python.exe" -m pip install -r requirements.txt || (echo Package install failed & pause & exit /b 1)
echo Downloading item names...
".venv\Scripts\python.exe" fetch_items.py
echo.
echo === Steam login ===
echo A browser window will open. Log in with Steam and allow Rust+.
".venv\Scripts\python.exe" setup_pairing.py || (echo Login did not finish. Run "Log In Again.bat" to retry. & pause & exit /b 1)
echo.
echo === Discord (optional) ===
set /p DISC="Set up the Discord bot now? (y/n): "
if /i "%DISC%"=="y" ".venv\Scripts\python.exe" set_discord.py
echo.
echo Done! Double-click "Start Bot.bat" to run the bot, then pair your server in Rust (ESC - Rust+ - Pair).
pause
