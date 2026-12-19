@echo off
setlocal
chcp 65001 >nul 2>&1

REM ============================================================================
REM End-to-End Windows Server Boot Launcher — Ollama (Qwen3.5-9B) + APEX AI UI
REM Exposes UI & OpenAI API on http://<SERVER_IP>:5000/
REM
REM Optional overrides (set before running or uncomment below):
REM   set "MODEL=qwen3.5:9b"
REM   set "BIND_HOST=0.0.0.0"
REM   set "PORT=5000"
REM   set "OLLAMA_MODELS=D:\Models\ollama"
REM   set "API_KEY="
REM ============================================================================

set "SCRIPT_DIR=%~dp0"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

where python >nul 2>&1
if errorlevel 1 (
    echo [error] python.exe not found on PATH. Install Python 3.10+ from https://www.python.org/downloads/windows/
    pause
    exit /b 1
)

python "%SCRIPT_DIR%windows_launcher.py" ollama "%~1"
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" (
    echo.
    echo [failed] Startup exited with code %RC%. Review the message above.
    pause
)
endlocal
exit /b %RC%
