@echo off
setlocal
cd /d "%~dp0"
set TDE_TW=1
set PYTHONUTF8=1
".venv\Scripts\python.exe" app.py %*
if errorlevel 1 pause
