@echo off
cd /d "%~dp0backend"
if not exist .venv\Scripts\python.exe (
  py -3.11 -m venv .venv || goto :fail
)
if not exist .venv\.installed (
  .venv\Scripts\python.exe -m pip install -r requirements.txt || goto :fail
  echo installed>.venv\.installed
)
.venv\Scripts\python.exe run.py
if errorlevel 1 goto :fail
exit /b 0
:fail
echo Backend startup failed. Check Python 3.11 and dependencies.
pause
exit /b 1
