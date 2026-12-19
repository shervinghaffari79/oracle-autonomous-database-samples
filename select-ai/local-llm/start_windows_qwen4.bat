@echo off
setlocal
chcp 65001 >nul 2>&1

REM ============================================================================
REM End-to-End Windows Server Boot Launcher — Qwen4 (llama-server) + APEX AI UI
REM Exposes UI & OpenAI API on http://<SERVER_IP>:5000/
REM
REM Usage:
REM   start_windows_qwen4.bat "E:\Qwen4\Qwen4-35B-A3B-Q5_K_M.gguf"
REM   start_windows_qwen4.bat "D:\models\qwen4"
REM
REM Optional overrides (set before running or uncomment below):
REM   set "LLAMA_SERVER=E:\llama-cpp\llama-server.exe"
REM   set "N_CPU_MOE=28"
REM   set "CTX_SIZE=8192"
REM   set "BIND_HOST=0.0.0.0"
REM   set "PORT=5000"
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

python "%SCRIPT_DIR%windows_launcher.py" qwen4 "%~1"
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" (
    echo.
    echo [failed] Startup exited with code %RC%. Review the message above.
    pause
)
endlocal
exit /b %RC%
