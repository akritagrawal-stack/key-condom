@echo off
where python >nul 2>nul || (echo Install Python 3 from python.org first. & pause & exit /b 1)
if exist "%~dp0claw.exe" if exist "%~dp0app.html" (
  start "" "%~dp0claw.exe" open
  exit /b 0
)
python "%~dp0keycondom.py" onboard
pause
