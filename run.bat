@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo First run: setting up Python environment...
    python -m venv .venv || goto :error
    ".venv\Scripts\python.exe" -m pip install --quiet -r requirements.txt || goto :error
)
if not exist ".env" (
    echo No .env file found - you will be asked for your Soulseek login.
    echo Tip: copy .env.example to .env and fill it in to skip this.
)

if "%~1"=="" goto :ask
".venv\Scripts\python.exe" -m sc2ss %*
goto :end

:ask
set /p "URL=Paste a SoundCloud playlist URL: "
".venv\Scripts\python.exe" -m sc2ss "%URL%"
goto :end

:error
echo Setup failed. Is Python 3.10+ installed and on PATH?

:end
pause
