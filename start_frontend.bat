@echo off
cd /d "%~dp0frontend"
if not exist node_modules (
  call npm install || goto :fail
)
call npm run dev
if errorlevel 1 goto :fail
exit /b 0
:fail
echo Frontend startup failed. Check Node.js and npm.
pause
exit /b 1
