@echo off
setlocal EnableExtensions EnableDelayedExpansion

REM ============================================================================
REM Local SQL & AI Assistant (Qwen3.5-9B) — Windows Server Launcher (cmd.exe)
REM No API key required on your local LAN. Opens on http://<LOCAL_IP>:5000/
REM
REM Optional environment overrides:
REM   set BIND_HOST=0.0.0.0      (or a specific IP like 192.168.1.50)
REM   set PORT=5000
REM   set MODEL=qwen3.5:9b
REM   set ORACLE_USER=myuser     (optional: auto-connect to real Oracle DB)
REM   set ORACLE_PASSWORD=mypass
REM   set ORACLE_DSN=host:1521/FREEPDB1
REM   set API_KEY=               (leave empty for no login screen on LAN)
REM ============================================================================

set "SCRIPT_DIR=%~dp0"
if "%BIND_HOST%"=="" set "BIND_HOST=0.0.0.0"
if "%PORT%"=="" set "PORT=5000"
if "%MODEL%"=="" set "MODEL=qwen3.5:9b"
if "%THINKING_MODE%"=="" set "THINKING_MODE=off"

where python >nul 2>&1
if errorlevel 1 (
    echo [error] python not found on PATH. Install Python 3.10+ from https://www.python.org/downloads/windows/
    exit /b 1
)
where ollama >nul 2>&1
if errorlevel 1 (
    echo [error] ollama not found on PATH. Install Ollama for Windows from https://ollama.com/download/windows
    exit /b 1
)

REM Detect GPU (T4 16GB -> 8192 ctx, L4 24GB+ -> 32768 ctx)
set "GPU_NAME=Unknown GPU"
set "GPU_VRAM=0"
set "OLLAMA_CTX=8192"
where nvidia-smi >nul 2>&1
if not errorlevel 1 (
    for /f "tokens=1,2 delims=," %%A in ('nvidia-smi --query-gpu^=name^,memory.total --format^=csv^,noheader^,nounits') do (
        set "GPU_NAME=%%A"
        set "GPU_VRAM=%%B"
        goto :gpu_done
    )
)
:gpu_done
for /f "tokens=* delims= " %%A in ("%GPU_VRAM%") do set "GPU_VRAM=%%A"
if %GPU_VRAM% GEQ 22000 set "OLLAMA_CTX=32768"
echo [gpu] %GPU_NAME% (%GPU_VRAM% MiB) ^| context=%OLLAMA_CTX%

REM Detect local LAN IPv4
set "LOCAL_IP=%BIND_HOST%"
if "%BIND_HOST%"=="0.0.0.0" (
    for /f "delims=" %%I in ('python -c "import socket; s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM); s.connect(('8.8.8.8',80)); print(s.getsockname()[0]); s.close()" 2^>nul') do set "LOCAL_IP=%%I"
    if "!LOCAL_IP!"=="0.0.0.0" set "LOCAL_IP=127.0.0.1"
)

REM Start Ollama on loopback 127.0.0.1:11434
set "OLLAMA_HOST=127.0.0.1:11434"
set "OLLAMA_CONTEXT_LENGTH=%OLLAMA_CTX%"
set "OLLAMA_NUM_PARALLEL=1"
set "OLLAMA_FLASH_ATTENTION=1"
set "OLLAMA_KV_CACHE_TYPE=q8_0"
set "OLLAMA_KEEP_ALIVE=-1"

curl -sf http://127.0.0.1:11434/api/tags >nul 2>&1
if errorlevel 1 (
    echo [ollama] Starting Ollama on 127.0.0.1:11434...
    start "" /B ollama serve >"%TEMP%\ollama_server.log" 2>&1
    for /L %%N in (1,1,30) do (
        timeout /t 1 /nobreak >nul
        curl -sf http://127.0.0.1:11434/api/tags >nul 2>&1 && goto :ollama_ready
    )
    echo [error] Ollama failed to start. Check %TEMP%\ollama_server.log
    exit /b 1
)
:ollama_ready

echo [ollama] Ensuring %MODEL% is available...
ollama pull %MODEL%
if errorlevel 1 exit /b 1

echo [ollama] Warming up %MODEL% in GPU VRAM...
curl -sf http://127.0.0.1:11434/v1/chat/completions -H "Content-Type: application/json" -d "{\"model\":\"%MODEL%\",\"messages\":[{\"role\":\"user\",\"content\":\"OK\"}],\"max_tokens\":4,\"think\":false,\"stream\":false}" >nul

set "UPSTREAM_URL=http://127.0.0.1:11434"
set "UPSTREAM_BACKEND=ollama"
set "PROXY_HOST=%BIND_HOST%"
set "PROXY_PORT=%PORT%"
set "DEFAULT_MODEL=%MODEL%"

echo.
echo ========================================================================
echo  Local SQL ^& AI Assistant (Qwen3.5-9B) Ready
echo ========================================================================
echo  Open UI:     http://%LOCAL_IP%:%PORT%/
echo  Health:      http://%LOCAL_IP%:%PORT%/health
echo  OpenAI API:  http://%LOCAL_IP%:%PORT%/v1
if "%API_KEY%"=="" (
    echo  Auth:        Disabled (direct open on local network)
) else (
    echo  Auth:        Enabled (API_KEY set)
)
echo ------------------------------------------------------------------------
echo  To connect a real Oracle DB: click "Connect Oracle DB" in the top bar
echo  (requires: pip install oracledb)
echo  If blocked from other LAN PCs, run once in Admin cmd.exe:
echo    netsh advfirewall firewall add rule name="Local LLM SQL UI (TCP %PORT%)" dir=in action=allow protocol=TCP localport=%PORT%
echo ========================================================================
echo.

python "%SCRIPT_DIR%openai_auth_proxy.py"
endlocal
