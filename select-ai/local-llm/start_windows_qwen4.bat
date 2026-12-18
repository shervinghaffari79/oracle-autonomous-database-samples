@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul 2>&1

REM ============================================================================
REM End-to-End Windows Server Boot Launcher — Qwen4 (llama-server) + APEX AI UI
REM Exposes Interactive Report UI & OpenAI API on http://<SERVER_IP>:5000/
REM
REM Usage:
REM   1. Double-click, or pass your Qwen4 GGUF file/folder as an argument:
REM        start_windows_qwen4.bat "D:\models\Qwen4-35B-A3B-UD-IQ2_XS-00001-of-00002.gguf"
REM        start_windows_qwen4.bat "D:\models\qwen4"
REM   2. Right-click -> "Run as administrator" ONCE so Windows Firewall opens
REM      TCP 5000 on Domain/Private/Public profiles & unblocks python.exe.
REM
REM Optional overrides (uncomment here or set in cmd.exe before running):
REM   set "MODEL_PATH=C:\models\qwen4\Qwen4-35B-A3B-UD-IQ2_XS-00001-of-00002.gguf"
REM   set "LLAMA_SERVER=C:\llama.cpp\llama-server.exe"
REM   set "BIND_HOST=0.0.0.0"       (0.0.0.0 = expose on all network interfaces)
REM   set "PORT=5000"               (external UI & OpenAI API port)
REM   set "LLAMA_PORT=8001"         (internal loopback port for llama-server)
REM   set "ENGRAM_OFFLOAD=auto"     (auto | on | off)
REM   set "N_CPU_MOE="              (optional: e.g. 28 for Q5_K_M hybrid MoE offload; sets --fit off --n-cpu-moe N)
REM   set "CTX_SIZE="               (optional: override context length, e.g. 8192)
REM   set "THINKING_MODE=off"       (off | on)
REM   set "API_KEY="                (leave empty for open LAN UI)
REM   set "ORACLE_USER="            (optional: auto-connect to Oracle DB)
REM   set "ORACLE_PASSWORD="
REM   set "ORACLE_DSN="             (e.g. host:1521/FREEPDB1)
REM   set "ORACLE_SCHEMA="
REM ============================================================================

set "SCRIPT_DIR=%~dp0"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

if not "%~1"=="" set "MODEL_PATH=%~1"
if "%BIND_HOST%"=="" set "BIND_HOST=0.0.0.0"
if "%PORT%"=="" set "PORT=5000"
if "%LLAMA_PORT%"=="" set "LLAMA_PORT=8001"
if "%ENGRAM_OFFLOAD%"=="" set "ENGRAM_OFFLOAD=auto"
if "%THINKING_MODE%"=="" set "THINKING_MODE=off"
set "LLAMA_LOG=%TEMP%\llama_server_qwen4.log"
set "TMP_INFO=%TEMP%\qwen4_boot_info.txt"

echo ========================================================================
echo  Booting Qwen4 (llama-server) + APEX AI Report Server (End-to-End)
echo ========================================================================

REM ----------------------------------------------------------------------------
REM 1. Locate Python & proxy script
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
echo [check] Python:       %PYTHON_EXE%

REM ----------------------------------------------------------------------------
REM 2. Locate llama-server.exe
REM ----------------------------------------------------------------------------
if not "%LLAMA_SERVER%"=="" if exist "%LLAMA_SERVER%" goto :llama_found
set "LLAMA_SERVER="
for /f "delims=" %%L in ('where llama-server 2^>nul') do (
    if "!LLAMA_SERVER!"=="" set "LLAMA_SERVER=%%L"
)
if not "%LLAMA_SERVER%"=="" goto :llama_found
for %%D in ("%SCRIPT_DIR%llama-server.exe" "%SCRIPT_DIR%llama\llama-server.exe" "C:\llama.cpp\llama-server.exe" "C:\llama\llama-server.exe" "C:\tools\llama.cpp\llama-server.exe" "%USERPROFILE%\llama.cpp\llama-server.exe") do (
    if "!LLAMA_SERVER!"=="" if exist %%~D set "LLAMA_SERVER=%%~D"
)
if "%LLAMA_SERVER%"=="" (
    echo [error] llama-server.exe not found on PATH or standard folders.
    echo         Set LLAMA_SERVER before running, e.g.:
    echo           set LLAMA_SERVER=C:\llama.cpp\llama-server.exe
    goto :fail
)
:llama_found
echo [check] llama-server: %LLAMA_SERVER%

REM ----------------------------------------------------------------------------
REM 3. Resolve Qwen4 GGUF path (file, directory, or default models folder)
REM ----------------------------------------------------------------------------
set "RESOLVED_GGUF="
set "MODEL_ALIAS="
"%PYTHON_EXE%" -c "import glob, os, re, sys; arg, sdir = sys.argv[1], sys.argv[2]; cands = [arg] if arg else [os.path.join(sdir, 'models'), r'C:\models\qwen4', r'C:\models', os.path.join(os.path.expanduser('~'), 'models')]; pick = lambda p: (os.path.abspath(p) if os.path.isfile(p) else (sorted(glob.glob(os.path.join(p, '**', '*-00001-of-*.gguf'), recursive=True)) or [x for x in sorted(glob.glob(os.path.join(p, '**', '*.gguf'), recursive=True)) if 'mmproj' not in os.path.basename(x).lower()] or [''])[0]) if (p and os.path.exists(p)) else ''; found = next((r for r in (pick(c) for c in cands) if r), ''); alias = re.sub(r'-\d{5}-of-\d{5}$', '', os.path.splitext(os.path.basename(found))[0]) if found else ''; print(f'{found}|{alias}')" "%MODEL_PATH%" "%SCRIPT_DIR%" > "%TMP_INFO%" 2>nul
for /f "usebackq tokens=1,2 delims=|" %%A in ("%TMP_INFO%") do (
    set "RESOLVED_GGUF=%%A"
    set "MODEL_ALIAS=%%B"
)
if "%RESOLVED_GGUF%"=="" (
    echo [error] No Qwen4 .gguf file found.
    echo         Pass your GGUF file or folder path as an argument, e.g.:
    echo           start_windows_qwen4.bat "D:\models\Qwen4-35B-A3B-UD-IQ2_XS-00001-of-00002.gguf"
    echo         Or set MODEL_PATH before running:
    echo           set MODEL_PATH=D:\models\qwen4
    goto :fail
)
if not "%MODEL%"=="" set "MODEL_ALIAS=%MODEL%"
echo [model] GGUF Path:    %RESOLVED_GGUF%
echo [model] Model Alias:  %MODEL_ALIAS%

REM ----------------------------------------------------------------------------
REM 4. Detect NVIDIA GPU VRAM, context size, and Server LAN IPv4
REM ----------------------------------------------------------------------------
set "GPU_NAME=CPU / No NVIDIA GPU"
set "GPU_VRAM=0"
set "LLAMA_CTX=16384"
set "GPU_LAYERS=0"
"%PYTHON_EXE%" -c "import subprocess; p = subprocess.run(['nvidia-smi', '--query-gpu=name,memory.total', '--format=csv,noheader,nounits'], capture_output=True, text=True); lines = p.stdout.strip().splitlines() if p.returncode == 0 else []; parts = lines[0].split(',') if lines else []; name = parts[0].strip() if len(parts) >= 1 else 'CPU / No NVIDIA GPU'; vram = int(float(parts[1].strip())) if len(parts) >= 2 and parts[1].strip().replace('.', '', 1).isdigit() else 0; ctx = 32768 if vram >= 22000 else (16384 if vram >= 14000 else 8192); ngl = 99 if vram > 0 else 0; print(f'{name}|{vram}|{ctx}|{ngl}')" > "%TMP_INFO%" 2>nul
for /f "usebackq tokens=1,2,3,4 delims=|" %%A in ("%TMP_INFO%") do (
    set "GPU_NAME=%%A"
    set "GPU_VRAM=%%B"
    set "LLAMA_CTX=%%C"
    set "GPU_LAYERS=%%D"
)
if not "%CTX_SIZE%"=="" set "LLAMA_CTX=%CTX_SIZE%"
echo [gpu]   %GPU_NAME% (%GPU_VRAM% MiB) ^| ctx=%LLAMA_CTX% ^| ngl=%GPU_LAYERS%

set "LOCAL_IP=%BIND_HOST%"
if not "%BIND_HOST%"=="0.0.0.0" goto :ip_done
set "LOCAL_IP=127.0.0.1"
"%PYTHON_EXE%" -c "import socket; s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.connect(('8.8.8.8', 80)); print(s.getsockname()[0]); s.close()" > "%TMP_INFO%" 2>nul
for /f "usebackq delims=" %%I in ("%TMP_INFO%") do set "LOCAL_IP=%%I"
:ip_done
echo [net]   Bind=%BIND_HOST%:%PORT% ^| Server LAN IP=%LOCAL_IP%

REM ----------------------------------------------------------------------------
REM 5. Windows Firewall: open TCP %PORT% on ALL profiles & unblock python.exe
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
echo [fw]    and choose "Run as administrator" ONCE to open TCP %PORT% and unblock python.exe.

:fw_done

REM ----------------------------------------------------------------------------
REM 6. Clean stale listeners on proxy port (%PORT%) and llama port (%LLAMA_PORT%)
REM ----------------------------------------------------------------------------
"%PYTHON_EXE%" -c "import os, re, subprocess, sys; ports = [int(sys.argv[1]), int(sys.argv[2])]; out = subprocess.run(['netstat', '-ano', '-p', 'TCP'], capture_output=True, text=True).stdout; self_pid = os.getpid(); img = lambda pid: subprocess.run(['tasklist', '/FI', f'PID eq {pid}', '/FO', 'CSV', '/NH'], capture_output=True, text=True).stdout.strip(); hits = [(pt, int(m.group(1))) for pt in ports for line in out.splitlines() for m in [re.search(rf':{pt}\s+\S+\s+LISTENING\s+(\d+)\s*$', line)] if m and int(m.group(1)) != self_pid]; seen = set(); uniq = [x for x in hits if not (x in seen or seen.add(x))]; info = [(pt, p, img(p)) for pt, p in uniq]; [print(f'[clean] Stopping stale process on port {pt}: {t}') or subprocess.run(['taskkill', '/PID', str(p), '/F'], capture_output=True) for pt, p, t in info if ('python' in t.lower() or 'llama-server' in t.lower())]; blk = [(pt, p, t) for pt, p, t in info if not ('python' in t.lower() or 'llama-server' in t.lower())]; [print(f'[error] Port {pt} is already in use by: {t}') for pt, p, t in blk]; sys.exit(2 if blk else 0)" %PORT% %LLAMA_PORT%
if errorlevel 2 goto :fail

REM ----------------------------------------------------------------------------
REM 7. Boot llama-server.exe with Qwen4 Engram offload & wait for /health OK
REM ----------------------------------------------------------------------------
echo [llama] Starting llama-server on 127.0.0.1:%LLAMA_PORT% (log: %LLAMA_LOG%)...
set "LLAMA_PID="
"%PYTHON_EXE%" -c "import os, subprocess, sys; exe, gguf, alias, port, ctx, ngl, engram, think, logp = sys.argv[1:10]; n_moe = os.environ.get('N_CPU_MOE', '').strip(); h = subprocess.run([exe, '--help'], capture_output=True, text=True, errors='ignore').stdout; args = [exe, '-m', gguf, '--alias', alias, '--host', '127.0.0.1', '--port', port, '--jinja', '-c', ctx, '-np', '1', '-ngl', ngl] + (['--no-webui'] if '--no-webui' in h else []) + (['--fit', 'off', '--n-cpu-moe', n_moe] if (n_moe and '--n-cpu-moe' in h) else (['--fit', 'on'] if '--fit' in h else [])) + (['--load-mode', 'mmap'] if '--load-mode' in h else []) + (['--lazy-mode', 'on'] if '--lazy-mode' in h else []) + (['--flash-attn', 'on'] if '--flash-attn' in h else []) + (['--cache-type-k', 'q8_0', '--cache-type-v', 'q8_0'] if '--cache-type-k' in h else []) + (['-ot', 'per_layer_token_embd=CPU'] if ((engram == 'on' or (engram == 'auto' and 'qwen4' in os.path.basename(gguf).lower())) and ('-ot' in h or '--override-tensor' in h)) else []) + (['--reasoning-budget', '0'] if (think == 'off' and '--reasoning-budget' in h) else []) + (['--reasoning', 'off'] if (think == 'off' and ('--reasoning ' in h or '--reasoning,' in h)) else []); p = subprocess.Popen(args, stdout=open(logp, 'wb'), stderr=subprocess.STDOUT, creationflags=0x00000200); print(p.pid)" "%LLAMA_SERVER%" "%RESOLVED_GGUF%" "%MODEL_ALIAS%" "%LLAMA_PORT%" "%LLAMA_CTX%" "%GPU_LAYERS%" "%ENGRAM_OFFLOAD%" "%THINKING_MODE%" "%LLAMA_LOG%" > "%TMP_INFO%"
for /f "usebackq delims=" %%P in ("%TMP_INFO%") do set "LLAMA_PID=%%P"
if "%LLAMA_PID%"=="" (
    echo [error] Failed to spawn llama-server.exe. Check "%LLAMA_LOG%".
    goto :fail
)
echo [llama] Started PID %LLAMA_PID% — waiting for weights to load on 127.0.0.1:%LLAMA_PORT%...

for /L %%I in (1,1,180) do (
    curl.exe -sf "http://127.0.0.1:%LLAMA_PORT%/health" 2>nul | findstr /I "ok" >nul 2>&1
    if not errorlevel 1 goto :llama_ready
    tasklist /FI "PID eq %LLAMA_PID%" /NH 2>nul | findstr /C:"%LLAMA_PID%" >nul 2>&1
    if errorlevel 1 goto :llama_crashed
    set /a "MOD=%%I %% 5"
    if !MOD!==0 echo [llama] Still loading model weights...
    timeout /t 2 /nobreak >nul
)
echo [error] Timed out waiting for llama-server on port %LLAMA_PORT%. Check "%LLAMA_LOG%".
goto :fail_cleanup

:llama_crashed
echo [error] llama-server (PID %LLAMA_PID%) exited unexpectedly. Last 30 lines of log:
powershell -NoProfile -Command "Get-Content -Path '%LLAMA_LOG%' -Tail 30" 2>nul
goto :fail_cleanup

:llama_ready
echo [llama] Ready on http://127.0.0.1:%LLAMA_PORT%/health

echo [llama] Warming up %MODEL_ALIAS%...
"%PYTHON_EXE%" -c "import json, sys, urllib.request; port, model = sys.argv[1], sys.argv[2]; body = json.dumps({'model': model, 'messages': [{'role': 'user', 'content': 'Reply OK'}], 'max_tokens': 8, 'temperature': 0.0, 'chat_template_kwargs': {'enable_thinking': False}}).encode(); req = urllib.request.Request(f'http://127.0.0.1:{port}/v1/chat/completions', data=body, headers={'Content-Type': 'application/json'}); data = json.loads(urllib.request.urlopen(req, timeout=180).read().decode()); print('[llama] Warmup OK ->', repr((data['choices'][0]['message'].get('content') or '').strip()[:40]))" "%LLAMA_PORT%" "%MODEL_ALIAS%"
if errorlevel 1 goto :fail_cleanup

REM ----------------------------------------------------------------------------
REM 8. Boot OpenAI Proxy + APEX AI UI on %BIND_HOST%:%PORT% + Live Self-Test
REM ----------------------------------------------------------------------------
set "UPSTREAM_URL=http://127.0.0.1:%LLAMA_PORT%"
set "UPSTREAM_BACKEND=llamacpp"
set "PROXY_HOST=%BIND_HOST%"
set "PROXY_PORT=%PORT%"
set "DEFAULT_MODEL=%MODEL_ALIAS%"

echo.
echo ========================================================================
echo  Qwen4 + APEX AI Report Server Ready
echo ========================================================================
echo  Local UI:    http://127.0.0.1:%PORT%/
echo  LAN UI:      http://%LOCAL_IP%:%PORT%/
echo  Health:      http://%LOCAL_IP%:%PORT%/health
echo  OpenAI API:  http://%LOCAL_IP%:%PORT%/v1
echo  Model:       %MODEL_ALIAS% (llama-server PID %LLAMA_PID%)
if "%API_KEY%"=="" (
    echo  Auth:        Disabled (open LAN UI)
) else (
    echo  Auth:        Enabled (Bearer API_KEY required)
)
echo  Stop Server: Press Ctrl+C in this window
echo ========================================================================
echo.

REM Automatic 1-shot end-to-end self-verification 2.5s after proxy binds port %PORT%
start "" /B "%PYTHON_EXE%" -c "import os, sys, time, urllib.request; port, ip, key = sys.argv[1], sys.argv[2], os.environ.get('API_KEY', ''); hdr = {'Authorization': 'Bearer ' + key} if key else {}; time.sleep(2.5); checks = [('loopback /health', f'http://127.0.0.1:{port}/health'), ('LAN IP /health', f'http://{ip}:{port}/health'), ('LAN IP /api/ui/meta', f'http://{ip}:{port}/api/ui/meta'), ('LAN IP /v1/models', f'http://{ip}:{port}/v1/models')]; test = lambda n, u: print(f'[verify] PASS {n} -> HTTP {urllib.request.urlopen(urllib.request.Request(u, headers=hdr), timeout=10).status}', flush=True); [test(n, u) for n, u in checks]" "%PORT%" "%LOCAL_IP%"

"%PYTHON_EXE%" "%SCRIPT_DIR%openai_auth_proxy.py"
set "EXIT_CODE=%ERRORLEVEL%"

echo.
echo [shutdown] Stopping llama-server (PID %LLAMA_PID%)...
taskkill /PID %LLAMA_PID% /F >nul 2>&1
if not "%EXIT_CODE%"=="0" (
    echo [error] Proxy exited with code %EXIT_CODE%.
    goto :fail
)
endlocal
exit /b 0

:fail_cleanup
if not "%LLAMA_PID%"=="" taskkill /PID %LLAMA_PID% /F >nul 2>&1

:fail
echo.
echo [failed] Startup did not complete. Review the error above.
pause
endlocal
exit /b 1
