@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo First run: setting up Python environment...
    python -m venv .venv || goto :error
)
".venv\Scripts\python.exe" -c "import customtkinter, PIL, aioslsk, yt_dlp" 2>nul || (
    echo Installing dependencies...
    ".venv\Scripts\python.exe" -m pip install --quiet -r requirements.txt || goto :error
)

start "" ".venv\Scripts\pythonw.exe" -m sc2ss.gui
exit /b 0

:error
echo Setup failed. Is Python 3.10+ installed and on PATH?
pause
