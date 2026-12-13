@echo off
setlocal EnableExtensions EnableDelayedExpansion

REM ============================================================================
REM Ask Oracle Select AI + Qwen3.5-9B Windows Server Launcher (Pure cmd.exe)
REM Exposes Ask Oracle APEX UI & OpenAI-compatible API on port 5000 (LAN IP).
REM
REM Optional environment overrides before running:
REM   set BIND_HOST=0.0.0.0          (or your specific local IP, e.g. 192.168.1.50)
REM   set PORT=5000
REM   set API_KEY=sk-local-my-secret-key
REM   set MODEL=qwen3.5:9b
REM   set THINKING_MODE=off
REM ============================================================================

set "SCRIPT_DIR=%~dp0"
if "%BIND_HOST%"=="" set "BIND_HOST=0.0.0.0"
if "%PORT%"=="" set "PORT=5000"
if "%MODEL%"=="" set "MODEL=qwen3.5:9b"
if "%THINKING_MODE%"=="" set "THINKING_MODE=off"

REM 1. Check Python & Ollama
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

REM 2. Detect GPU (T4 16GB -> 8192 ctx, L4 24GB+ -> 32768 ctx)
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
echo [gpu] Detected: %GPU_NAME% (%GPU_VRAM% MiB) -^> OLLAMA_CONTEXT_LENGTH=%OLLAMA_CTX%

REM 3. Generate Bearer API key if not provided
if "%API_KEY%"=="" (
    for /f "delims=" %%K in ('python -c "import secrets; print('sk-local-' + secrets.token_urlsafe(24))"') do set "API_KEY=%%K"
)

REM 4. Detect local LAN IPv4 for display
set "LOCAL_IP=%BIND_HOST%"
if "%BIND_HOST%"=="0.0.0.0" (
    for /f "delims=" %%I in ('python -c "import socket; s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM); s.connect(('8.8.8.8',80)); print(s.getsockname()[0]); s.close()" 2^>nul') do set "LOCAL_IP=%%I"
    if "!LOCAL_IP!"=="0.0.0.0" set "LOCAL_IP=127.0.0.1"
)

REM 5. Configure and start Ollama on loopback 127.0.0.1:11434
set "OLLAMA_HOST=127.0.0.1:11434"
set "OLLAMA_CONTEXT_LENGTH=%OLLAMA_CTX%"
set "OLLAMA_NUM_PARALLEL=1"
set "OLLAMA_FLASH_ATTENTION=1"
set "OLLAMA_KV_CACHE_TYPE=q8_0"
set "OLLAMA_KEEP_ALIVE=-1"

curl -sf http://127.0.0.1:11434/api/tags >nul 2>&1
if errorlevel 1 (
    echo [ollama] Starting Ollama server on 127.0.0.1:11434...
    start "" /B ollama serve >"%TEMP%\ollama_server.log" 2>&1
    for /L %%N in (1,1,30) do (
        timeout /t 1 /nobreak >nul
        curl -sf http://127.0.0.1:11434/api/tags >nul 2>&1 && goto :ollama_ready
    )
    echo [error] Ollama failed to start on 127.0.0.1:11434. Check %TEMP%\ollama_server.log
    exit /b 1
) else (
    echo [ollama] Existing Ollama service detected on 127.0.0.1:11434.
)
:ollama_ready

echo [ollama] Pulling model %MODEL%...
ollama pull %MODEL%
if errorlevel 1 exit /b 1

echo [ollama] Warming up %MODEL% into GPU VRAM...
curl -sf http://127.0.0.1:11434/v1/chat/completions -H "Content-Type: application/json" -d "{\"model\":\"%MODEL%\",\"messages\":[{\"role\":\"user\",\"content\":\"OK\"}],\"max_tokens\":4,\"think\":false,\"stream\":false}" >nul

REM 6. Launch Authenticated Proxy + Ask Oracle APEX UI on BIND_HOST:PORT
set "UPSTREAM_URL=http://127.0.0.1:11434"
set "UPSTREAM_BACKEND=ollama"
set "PROXY_HOST=%BIND_HOST%"
set "PROXY_PORT=%PORT%"
set "DEFAULT_MODEL=%MODEL%"

echo.
echo ========================================================================
echo  Ask Oracle Select AI + Qwen3.5-9B Server Starting (cmd.exe)
echo ========================================================================
echo  GPU:             %GPU_NAME% (%GPU_VRAM% MiB) ^| Context: %OLLAMA_CTX%
echo  Model:           %MODEL% ^| Thinking: %THINKING_MODE%
echo  Bind Address:    %BIND_HOST%:%PORT%
echo  Ask Oracle UI:   http://%LOCAL_IP%:%PORT%/
echo  Health Check:    http://%LOCAL_IP%:%PORT%/health
echo  OpenAI API Base: http://%LOCAL_IP%:%PORT%/v1
echo  Login Username:  askoracleadmin
echo  Bearer API Key:  %API_KEY%
echo ------------------------------------------------------------------------
echo  If blocked from other LAN hosts, run in an Admin cmd.exe:
echo    netsh advfirewall firewall add rule name="Ask Oracle Select AI (TCP %PORT%)" dir=in action=allow protocol=TCP localport=%PORT%
echo ========================================================================
echo.

python "%SCRIPT_DIR%openai_auth_proxy.py"
endlocal
