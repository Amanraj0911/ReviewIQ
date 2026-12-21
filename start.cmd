@echo off
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" goto install
where py >nul 2>nul
if errorlevel 1 (
  python -m venv .venv
) else (
  py -3 -m venv .venv
)
if errorlevel 1 goto failed
:install
if exist ".venv\reviewiq-installed" goto launch
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto failed
echo ok> ".venv\reviewiq-installed"
:launch
echo Open http://127.0.0.1:8787 in your browser. Press Ctrl+C to stop.
".venv\Scripts\python.exe" -m uvicorn reviewiq.app:app --host 127.0.0.1 --port 8787
if errorlevel 1 goto failed
exit /b 0
:failed
echo Setup or launch failed. Check Python 3.11+ and the error above.
pause
exit /b 1
