@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul 2>&1

REM ============================================================================
REM End-to-End Windows Server Boot Launcher (Ollama + Qwen3.5-9B + APEX AI UI)
REM Exposes UI & OpenAI API on http://<SERVER_IP>:5000/
REM
REM Tip: Right-click -> "Run as administrator" once so Windows Firewall opens
REM      TCP 5000 on ALL profiles and removes any hidden python.exe Block rules.
REM
REM Optional environment overrides (set before running if needed):
REM   set BIND_HOST=0.0.0.0        (default: 0.0.0.0 = all network interfaces)
REM   set PORT=5000                (default: 5000)
REM   set MODEL=qwen3.5:9b         (default: qwen3.5:9b)
REM   set OLLAMA_MODELS=D:\Models  (optional: custom Ollama models folder)
REM   set THINKING_MODE=off        (default: off)
REM   set API_KEY=                 (leave empty for open LAN UI)
REM   set ORACLE_USER=...          (optional: auto-connect to Oracle DB)
REM   set ORACLE_PASSWORD=...
REM   set ORACLE_DSN=host:1521/FREEPDB1
REM   set ORACLE_SCHEMA=...
REM ============================================================================

set "SCRIPT_DIR=%~dp0"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

if "%BIND_HOST%"=="" set "BIND_HOST=0.0.0.0"
if "%PORT%"=="" set "PORT=5000"
if "%MODEL%"=="" set "MODEL=qwen3.5:9b"
if "%THINKING_MODE%"=="" set "THINKING_MODE=off"

echo ========================================================================
echo  Booting Local LLM + APEX AI Report Server (End-to-End)
echo ========================================================================

REM ----------------------------------------------------------------------------
REM 1. Verify prerequisites (Python, Ollama, proxy files)
REM ----------------------------------------------------------------------------
set "PYTHON_EXE="
for /f "delims=" %%P in ('where python 2^>nul') do (
    if "!PYTHON_EXE!"=="" set "PYTHON_EXE=%%P"
)
if "%PYTHON_EXE%"=="" (
    echo [error] python.exe not found on PATH.
    echo         Install Python 3.10+ from https://www.python.org/downloads/windows/
    goto :fail
)
if not exist "%SCRIPT_DIR%openai_auth_proxy.py" (
    echo [error] Missing "%SCRIPT_DIR%openai_auth_proxy.py".
    goto :fail
)
where ollama >nul 2>&1
if errorlevel 1 (
    echo [error] ollama not found on PATH.
    echo         Install Ollama for Windows from https://ollama.com/download/windows
    goto :fail
)
echo [check] Python: %PYTHON_EXE%

REM ----------------------------------------------------------------------------
REM 2. Detect NVIDIA GPU VRAM and pick Ollama context length safely
REM ----------------------------------------------------------------------------
set "GPU_NAME=CPU / Unknown GPU"
set "GPU_VRAM=0"
set "OLLAMA_CTX=8192"
set "TMP_INFO=%TEMP%\ollama_boot_info.txt"
"%PYTHON_EXE%" -c "import subprocess; p = subprocess.run(['nvidia-smi', '--query-gpu=name,memory.total', '--format=csv,noheader,nounits'], capture_output=True, text=True); out = p.stdout.strip().splitlines() if p.returncode == 0 else []; parts = out[0].split(',') if out else []; name = parts[0].strip() if len(parts) >= 1 else 'CPU / Unknown GPU'; vram = int(float(parts[1].strip())) if len(parts) >= 2 and parts[1].strip().replace('.', '', 1).isdigit() else 0; ctx = 32768 if vram >= 22000 else (16384 if vram >= 14000 else 8192); print(f'{name}|{vram}|{ctx}')" > "%TMP_INFO%" 2>nul
for /f "usebackq tokens=1,2,3 delims=|" %%A in ("%TMP_INFO%") do (
    set "GPU_NAME=%%A"
    set "GPU_VRAM=%%B"
    set "OLLAMA_CTX=%%C"
)
echo [gpu]   %GPU_NAME% (%GPU_VRAM% MiB) ^| OLLAMA_CONTEXT_LENGTH=%OLLAMA_CTX%

REM ----------------------------------------------------------------------------
REM 3. Detect server LAN IPv4 address for display & self-verification
REM ----------------------------------------------------------------------------
set "LOCAL_IP=%BIND_HOST%"
if not "%BIND_HOST%"=="0.0.0.0" goto :ip_done
set "LOCAL_IP=127.0.0.1"
"%PYTHON_EXE%" -c "import socket; s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.connect(('8.8.8.8', 80)); print(s.getsockname()[0]); s.close()" > "%TMP_INFO%" 2>nul
for /f "usebackq delims=" %%I in ("%TMP_INFO%") do set "LOCAL_IP=%%I"
:ip_done
echo [net]   Bind=%BIND_HOST%:%PORT% ^| Server LAN IP=%LOCAL_IP%

REM ----------------------------------------------------------------------------
REM 4. Windows Firewall: open TCP %PORT% (ALL profiles) & unblock python.exe
REM ----------------------------------------------------------------------------
net session >nul 2>&1
if errorlevel 1 goto :fw_not_admin

echo [fw]    Running as Administrator — configuring Windows Firewall for TCP %PORT%...
netsh advfirewall firewall delete rule name="APEX AI Proxy TCP %PORT%" >nul 2>&1
netsh advfirewall firewall add rule name="APEX AI Proxy TCP %PORT%" dir=in action=allow protocol=TCP localport=%PORT% profile=any >nul 2>&1
netsh advfirewall firewall delete rule name="APEX AI Proxy Python" >nul 2>&1
netsh advfirewall firewall add rule name="APEX AI Proxy Python" dir=in action=allow program="%PYTHON_EXE%" protocol=TCP profile=any >nul 2>&1
powershell -NoProfile -ExecutionPolicy Bypass -Command "Get-NetFirewallApplicationFilter | Where-Object { $_.Program -like '*python*' } | Get-NetFirewallRule | Where-Object { $_.Action -eq 'Block' -and $_.Direction -eq 'Inbound' } | Disable-NetFirewallRule -ErrorAction SilentlyContinue" >nul 2>&1
echo [fw]    TCP %PORT% allowed on Domain/Private/Public profiles and python.exe unblocked.
goto :fw_done

:fw_not_admin
echo [fw]    Note: Not running as Administrator (skipping automatic firewall update).
echo [fw]    If other PCs cannot reach http://%LOCAL_IP%:%PORT%/, right-click this .bat
echo [fw]    and choose "Run as administrator" once to open TCP %PORT% and unblock python.exe.

:fw_done

REM ----------------------------------------------------------------------------
REM 5. Free port %PORT% from any stale previous openai_auth_proxy.py listener
REM ----------------------------------------------------------------------------
"%PYTHON_EXE%" -c "import os, re, subprocess, sys; port=int(sys.argv[1]); out=subprocess.run(['netstat','-ano','-p','TCP'], capture_output=True, text=True).stdout; pids=set(); [pids.add(int(m.group(1))) for line in out.splitlines() for m in [re.search(rf':{port}\s+\S+\s+LISTENING\s+(\d+)\s*$', line)] if m]; self_pid=os.getpid(); [subprocess.run(['taskkill','/PID',str(p),'/F'], capture_output=True) for p in pids if p!=self_pid and 'python' in subprocess.run(['tasklist','/FI',f'PID eq {p}','/FO','CSV','/NH'], capture_output=True, text=True).stdout.lower()]; rem=[p for p in pids if p!=self_pid and 'python' not in subprocess.run(['tasklist','/FI',f'PID eq {p}','/FO','CSV','/NH'], capture_output=True, text=True).stdout.lower()]; rem and (print(f'[error] Port {port} is already in use by non-Python PID(s): {rem}. Stop them or set PORT=5001.') or sys.exit(2))" %PORT%
if errorlevel 2 goto :fail

REM ----------------------------------------------------------------------------
REM 6. Start Ollama on 127.0.0.1:11434, ensure %MODEL% exists, warm up VRAM
REM ----------------------------------------------------------------------------
set "OLLAMA_HOST=127.0.0.1:11434"
set "OLLAMA_CONTEXT_LENGTH=%OLLAMA_CTX%"
set "OLLAMA_NUM_PARALLEL=1"
set "OLLAMA_FLASH_ATTENTION=1"
set "OLLAMA_KV_CACHE_TYPE=q8_0"
set "OLLAMA_KEEP_ALIVE=-1"

curl.exe -sf http://127.0.0.1:11434/api/tags >nul 2>&1
if not errorlevel 1 goto :ollama_ready

echo [ollama] Starting Ollama service on 127.0.0.1:11434...
start "" /B ollama serve >"%TEMP%\ollama_server.log" 2>&1
for /L %%N in (1,1,30) do (
    timeout /t 1 /nobreak >nul
    curl.exe -sf http://127.0.0.1:11434/api/tags >nul 2>&1 && goto :ollama_ready
)
echo [error] Ollama failed to start on 127.0.0.1:11434. Check "%TEMP%\ollama_server.log".
goto :fail

:ollama_ready
echo [ollama] Service is online on 127.0.0.1:11434.

ollama show "%MODEL%" >nul 2>&1
if not errorlevel 1 goto :model_present

echo [ollama] Model "%MODEL%" not found locally — pulling now...
ollama pull "%MODEL%"
if errorlevel 1 (
    echo [error] Failed to pull Ollama model "%MODEL%".
    goto :fail
)
goto :model_warmup

:model_present
echo [ollama] Model "%MODEL%" found in local cache (skipping download).

:model_warmup
echo [ollama] Warming up "%MODEL%" in memory (thinking=%THINKING_MODE%)...
"%PYTHON_EXE%" -c "import json, sys, urllib.request; body=json.dumps({'model': sys.argv[1], 'messages': [{'role':'user','content':'Reply OK'}], 'max_tokens': 8, 'think': False, 'stream': False}).encode(); req=urllib.request.Request('http://127.0.0.1:11434/v1/chat/completions', data=body, headers={'Content-Type':'application/json'}); resp=urllib.request.urlopen(req, timeout=240); data=json.loads(resp.read().decode()); print('[ollama] Warmup OK ->', repr((data['choices'][0]['message'].get('content') or '').strip()[:40]))" "%MODEL%"
if errorlevel 1 (
    echo [error] Model warmup failed for "%MODEL%". Check Ollama logs.
    goto :fail
)

REM ----------------------------------------------------------------------------
REM 7. Launch Proxy on %BIND_HOST%:%PORT% + Automatic End-to-End Self-Test
REM ----------------------------------------------------------------------------
set "UPSTREAM_URL=http://127.0.0.1:11434"
set "UPSTREAM_BACKEND=ollama"
set "PROXY_HOST=%BIND_HOST%"
set "PROXY_PORT=%PORT%"
set "DEFAULT_MODEL=%MODEL%"

echo.
echo ========================================================================
echo  APEX AI Report Server Starting (Ollama ^+ %MODEL%)
echo ========================================================================
echo  Local UI:    http://127.0.0.1:%PORT%/
echo  LAN UI:      http://%LOCAL_IP%:%PORT%/
echo  Health:      http://%LOCAL_IP%:%PORT%/health
echo  OpenAI API:  http://%LOCAL_IP%:%PORT%/v1
if "%API_KEY%"=="" (
    echo  Auth:        Disabled (direct access on LAN)
) else (
    echo  Auth:        Enabled (Bearer API_KEY required)
)
echo  Stop Server: Press Ctrl+C in this window
echo ========================================================================
echo.

REM Run a 1-shot background self-test 2 seconds after the proxy starts
start "" /B "%PYTHON_EXE%" -c "import json, os, sys, time, urllib.request; port, ip, key = sys.argv[1], sys.argv[2], os.environ.get('API_KEY',''); hdr = {'Authorization': 'Bearer ' + key} if key else {}; time.sleep(2.0); urls = [('loopback /health', f'http://127.0.0.1:{port}/health'), ('LAN IP /health', f'http://{ip}:{port}/health'), ('LAN IP /api/ui/meta', f'http://{ip}:{port}/api/ui/meta')]; [print(f'[verify] PASS {name} -> HTTP {urllib.request.urlopen(urllib.request.Request(u, headers=hdr), timeout=8).status}') for name, u in urls]" "%PORT%" "%LOCAL_IP%"

"%PYTHON_EXE%" "%SCRIPT_DIR%openai_auth_proxy.py"
set "EXIT_CODE=%ERRORLEVEL%"
if not "%EXIT_CODE%"=="0" (
    echo.
    echo [error] Proxy exited with code %EXIT_CODE%.
    goto :fail
)
endlocal
exit /b 0

:fail
echo.
echo [failed] Startup did not complete. Review the error above.
pause
endlocal
exit /b 1
