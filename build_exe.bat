@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Run SC2SS.bat once first to set up Python.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" build_exe.py %*
pause
