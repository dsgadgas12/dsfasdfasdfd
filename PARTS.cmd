@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
if errorlevel 1 goto badpath
if not exist ".venv\Scripts\python.exe" (
    echo Run INSTALL.cmd first.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" run.py --open --ask-part-duration
if errorlevel 1 pause
exit /b %errorlevel%
:badpath
echo Cannot open the project folder. Move it to C:\StreamClips and try again.
pause
exit /b 1
