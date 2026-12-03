@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
if errorlevel 1 goto badpath
py -3.11 --version >nul 2>nul
if errorlevel 1 goto missing_python
if not exist ".venv\Scripts\python.exe" py -3.11 -m venv .venv
if errorlevel 1 goto fail
".venv\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 goto fail
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto fail
if not exist ".env" copy ".env.example" ".env" >nul
echo.
echo Install complete. Open .env and add your BotFather token.
pause
exit /b 0
:badpath
echo Cannot open the project folder.
goto fail
:missing_python
echo Python 3.11 launcher was not found. Install Python 3.11.
goto fail
:fail
echo Installation failed. Read the error above.
pause
exit /b 1
