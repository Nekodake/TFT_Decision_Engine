@echo off
setlocal
cd /d "%~dp0"
if not exist "%~dp0.venv\Scripts\pythonw.exe" goto missing
start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0app.py"
exit /b 0
:missing
echo Run install.cmd first to install the local environment.
pause
exit /b 1
