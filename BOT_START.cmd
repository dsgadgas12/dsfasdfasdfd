@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Run BOT_INSTALL.cmd first.
  pause
  exit /b 1
)
if not exist ".env" (
  echo .env file not found. Run BOT_INSTALL.cmd first.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" bot.py
if errorlevel 1 pause
