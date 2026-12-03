@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
if errorlevel 1 goto badpath
where ffmpeg >nul 2>nul
if errorlevel 1 goto missing_ffmpeg
where ffprobe >nul 2>nul
if errorlevel 1 goto missing_ffmpeg
py -3.11 --version >nul 2>nul
if errorlevel 1 goto missing_python
py -3.11 -m venv .venv
if errorlevel 1 goto fail
".venv\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 goto fail
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto fail
echo Installation complete. Now run START.cmd or PARTS.cmd.
pause
exit /b 0
:badpath
echo Cannot open the project folder. Move it to C:\StreamClips and try again.
goto fail
:missing_ffmpeg
echo FFmpeg and ffprobe were not found. Install FFmpeg, reopen this window, and run INSTALL.cmd again.
goto fail
:missing_python
echo Python 3.11 launcher was not found. Install Python 3.11 and run INSTALL.cmd again.
goto fail
:fail
echo Installation did not complete. Read the error above.
pause
exit /b 1
