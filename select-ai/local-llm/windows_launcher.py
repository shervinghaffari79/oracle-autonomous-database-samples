#!/usr/bin/env python3
"""
End-to-end Windows Server Boot Launcher for Local LLM + APEX AI Interactive Report UI.

Replaces fragile inline `python -c` commands in .bat files (which break under cmd.exe
EnableDelayedExpansion whenever `!` appears) with clean, readable Python 3 stdlib code.

Modes:
  python windows_launcher.py qwen4 [MODEL_PATH_OR_DIR]
  python windows_launcher.py ollama [MODEL_NAME]
"""

import ctypes
import glob
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _http_get(url: str, headers: dict | None = None, timeout: float = 8.0) -> tuple[int, str]:
    req = urllib.request.Request(url, headers=headers or {}, method="GET")
    with DIRECT_OPENER.open(req, timeout=timeout) as resp:
        return resp.status, resp.read().decode("utf-8", errors="replace")


def _http_post_json(url: str, payload: dict, timeout: float = 180.0) -> tuple[int, dict]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    with DIRECT_OPENER.open(req, timeout=timeout) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8", errors="replace"))


def _is_windows_admin() -> bool:
    if os.name != "nt":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _detect_gpu() -> tuple[str, int]:
    try:
        p = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if p.returncode == 0 and p.stdout.strip():
            parts = p.stdout.strip().splitlines()[0].split(",")
            name = parts[0].strip() if parts else "NVIDIA GPU"
            vram_str = parts[1].strip() if len(parts) >= 2 else "0"
            vram = int(float(vram_str)) if re.match(r"^\d+(?:\.\d+)?$", vram_str) else 0
            return name, vram
    except Exception:
        pass
    return "CPU / No NVIDIA GPU", 0


def _detect_lan_ip(bind_host: str) -> str:
    if bind_host and bind_host != "0.0.0.0":
        return bind_host
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
        finally:
            s.close()
    except Exception:
        pass
    return "127.0.0.1"


def _configure_windows_firewall(port: int, python_exe: str, local_ip: str) -> None:
    if os.name != "nt":
        return
    if not _is_windows_admin():
        print("[fw]    Note: Not running as Administrator (skipping automatic firewall update).")
        print(f"[fw]    If other PCs cannot reach http://{local_ip}:{port}/, right-click the .bat")
        print(f"[fw]    and choose 'Run as administrator' ONCE to open TCP {port} and unblock python.exe.")
        return

    print(f"[fw]    Running as Administrator — configuring Windows Firewall for TCP {port}...")
    cmds = [
        ["netsh", "advfirewall", "firewall", "delete", "rule", f"name=APEX AI Proxy TCP {port}"],
        [
            "netsh", "advfirewall", "firewall", "add", "rule",
            f"name=APEX AI Proxy TCP {port}", "dir=in", "action=allow",
            "protocol=TCP", f"localport={port}", "profile=any",
        ],
        ["netsh", "advfirewall", "firewall", "delete", "rule", "name=APEX AI Proxy Python"],
        [
            "netsh", "advfirewall", "firewall", "add", "rule",
            "name=APEX AI Proxy Python", "dir=in", "action=allow",
            f"program={python_exe}", "protocol=TCP", "profile=any",
        ],
        [
            "powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
            "Get-NetFirewallApplicationFilter | Where-Object { $_.Program -like '*python*' } | "
            "Get-NetFirewallRule | Where-Object { $_.Action -eq 'Block' -and $_.Direction -eq 'Inbound' } | "
            "Disable-NetFirewallRule -ErrorAction SilentlyContinue",
        ],
    ]
    for cmd in cmds:
        subprocess.run(cmd, capture_output=True)
    print(f"[fw]    TCP {port} allowed on Domain/Private/Public profiles and python.exe unblocked.")


def _check_windows_proxy_warning(local_ip: str, port: int) -> None:
    proxies = urllib.request.getproxies()
    http_proxy = proxies.get("http") or proxies.get("all") or ""
    if http_proxy and local_ip != "127.0.0.1":
        print(
            f"[net]   Detected Windows HTTP proxy ({http_proxy}). "
            f"If your browser shows 'Access Denied' on http://{local_ip}:{port}/, "
            f"add '{local_ip}' (or '{'.'.join(local_ip.split('.')[:2])}.*') to Windows Proxy Exceptions."
        )


def _clean_stale_ports(ports: list[int], allowed_names: tuple[str, ...]) -> None:
    if os.name != "nt":
        return
    try:
        out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True, timeout=10).stdout
    except Exception:
        return

    self_pid = os.getpid()
    parent_pid = os.getppid() if hasattr(os, "getppid") else -1
    blocked = []

    for port in ports:
        pids: set[int] = set()
        pat = re.compile(rf":{port}\s+\S+\s+LISTENING\s+(\d+)\s*$", re.IGNORECASE)
        for line in out.splitlines():
            m = pat.search(line)
            if m:
                pid = int(m.group(1))
                if pid not in (0, self_pid, parent_pid):
                    pids.add(pid)
        for pid in sorted(pids):
            info = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                capture_output=True,
                text=True,
            ).stdout.strip()
            low = info.lower()
            if any(name in low for name in allowed_names):
                print(f"[clean] Stopping stale process on port {port}: {info}")
                subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True)
            else:
                blocked.append((port, pid, info))

    if blocked:
        for port, pid, info in blocked:
            print(f"[error] Port {port} is already in use by PID {pid}: {info}")
        raise SystemExit(2)


def _locate_llama_server() -> str:
    env_exe = os.environ.get("LLAMA_SERVER", "").strip().strip('"')
    if env_exe and os.path.isfile(env_exe):
        return os.path.abspath(env_exe)

    which_exe = shutil.which("llama-server") or shutil.which("llama-server.exe")
    if which_exe:
        return os.path.abspath(which_exe)

    candidates = [
        os.path.join(SCRIPT_DIR, "llama-server.exe"),
        os.path.join(SCRIPT_DIR, "llama", "llama-server.exe"),
        r"C:\llama.cpp\llama-server.exe",
        r"C:\llama-cpp\llama-server.exe",
        r"C:\llama\llama-server.exe",
        r"C:\tools\llama.cpp\llama-server.exe",
        r"E:\llama-cpp\llama-server.exe",
        r"D:\llama-cpp\llama-server.exe",
        os.path.join(os.path.expanduser("~"), "llama.cpp", "llama-server.exe"),
    ]
    for cand in candidates:
        if os.path.isfile(cand):
            return os.path.abspath(cand)
    return ""


def _resolve_gguf(arg_path: str) -> tuple[str, str]:
    raw = (arg_path or os.environ.get("MODEL_PATH") or "").strip().strip('"')
    candidates = (
        [raw]
        if raw
        else [
            os.path.join(SCRIPT_DIR, "models"),
            r"C:\models\qwen4",
            r"C:\models",
            r"D:\models\qwen4",
            r"E:\Qwen4",
            os.path.join(os.path.expanduser("~"), "models"),
        ]
    )

    def _pick(p: str) -> str:
        if not p or not os.path.exists(p):
            return ""
        if os.path.isfile(p):
            return os.path.abspath(p)
        part1 = sorted(glob.glob(os.path.join(p, "**", "*-00001-of-*.gguf"), recursive=True))
        if part1:
            return os.path.abspath(part1[0])
        ggufs = [
            x
            for x in sorted(glob.glob(os.path.join(p, "**", "*.gguf"), recursive=True))
            if "mmproj" not in os.path.basename(x).lower()
        ]
        return os.path.abspath(ggufs[0]) if ggufs else ""

    found = ""
    for cand in candidates:
        found = _pick(cand)
        if found:
            break
    if not found:
        return "", ""

    stem = os.path.splitext(os.path.basename(found))[0]
    alias = re.sub(r"-\d{5}-of-\d{5}$", "", stem)
    return found, alias


def _start_background_verifier(port: int, local_ip: str, api_key: str) -> None:
    def _verify():
        time.sleep(2.5)
        hdr = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        checks = [
            ("loopback /health", f"http://127.0.0.1:{port}/health"),
            ("LAN IP /health", f"http://{local_ip}:{port}/health"),
            ("LAN IP /api/ui/meta", f"http://{local_ip}:{port}/api/ui/meta"),
            ("LAN IP /v1/models", f"http://{local_ip}:{port}/v1/models"),
        ]
        for label, url in checks:
            try:
                status, _ = _http_get(url, headers=hdr, timeout=10.0)
                print(f"[verify] PASS {label} ({url}) -> HTTP {status}", flush=True)
            except Exception as ex:
                print(f"[verify] FAIL {label} ({url}) -> {ex}", flush=True)

    t = threading.Thread(target=_verify, daemon=True)
    t.start()


def _run_proxy_foreground(
    *,
    upstream_url: str,
    upstream_backend: str,
    bind_host: str,
    port: int,
    model_alias: str,
    thinking_mode: str,
    api_key: str,
    local_ip: str,
    engine_label: str,
) -> int:
    proxy_script = os.path.join(SCRIPT_DIR, "openai_auth_proxy.py")
    if not os.path.isfile(proxy_script):
        print(f"[error] Missing proxy script: {proxy_script}")
        return 1

    env = os.environ.copy()
    env["UPSTREAM_URL"] = upstream_url
    env["UPSTREAM_BACKEND"] = upstream_backend
    env["PROXY_HOST"] = bind_host
    env["PROXY_PORT"] = str(port)
    env["DEFAULT_MODEL"] = model_alias
    env["THINKING_MODE"] = thinking_mode
    env["API_KEY"] = api_key
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"

    print()
    print("=" * 72)
    print(f" {engine_label} + APEX AI Report Server Ready")
    print("=" * 72)
    print(f" Local UI:    http://127.0.0.1:{port}/")
    print(f" LAN UI:      http://{local_ip}:{port}/")
    print(f" Health:      http://{local_ip}:{port}/health")
    print(f" OpenAI API:  http://{local_ip}:{port}/v1")
    print(f" Model:       {model_alias}")
    print(f" Auth:        {'Enabled (Bearer API_KEY required)' if api_key else 'Disabled (open LAN UI)'}")
    print(" Stop Server: Press Ctrl+C in this window")
    print("=" * 72)
    print(flush=True)

    _start_background_verifier(port, local_ip, api_key)

    proc = subprocess.Popen([sys.executable, proxy_script], env=env)
    try:
        return proc.wait()
    except KeyboardInterrupt:
        print("\n[shutdown] Ctrl+C received — stopping proxy...", flush=True)
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        return 0


def launch_qwen4(arg_model_path: str) -> int:
    bind_host = os.environ.get("BIND_HOST", "0.0.0.0").strip() or "0.0.0.0"
    port = int(os.environ.get("PORT", "5000") or "5000")
    llama_port = int(os.environ.get("LLAMA_PORT", "8001") or "8001")
    engram_offload = os.environ.get("ENGRAM_OFFLOAD", "auto").strip().lower() or "auto"
    thinking_mode = os.environ.get("THINKING_MODE", "off").strip().lower() or "off"
    n_cpu_moe = os.environ.get("N_CPU_MOE", "").strip()
    api_key = os.environ.get("API_KEY", "").strip()
    llama_log = os.environ.get("LLAMA_LOG", os.path.join(os.environ.get("TEMP", "/tmp"), "llama_server_qwen4.log"))

    print("=" * 72)
    print(" Booting Qwen4 (llama-server) + APEX AI Report Server (End-to-End)")
    print("=" * 72)
    print(f"[check] Python:       {sys.executable}")

    llama_exe = _locate_llama_server()
    if not llama_exe:
        print("[error] llama-server.exe not found on PATH or standard folders.")
        print(r"        Set LLAMA_SERVER before running, e.g.: set LLAMA_SERVER=E:\llama-cpp\llama-server.exe")
        return 1
    print(f"[check] llama-server: {llama_exe}")

    gguf_path, auto_alias = _resolve_gguf(arg_model_path)
    if not gguf_path:
        print("[error] No Qwen4 .gguf file found.")
        print(r'        Pass your GGUF file or folder path: start_windows_qwen4.bat "E:\Qwen4\Qwen4-35B-A3B-Q5_K_M.gguf"')
        return 1
    model_alias = os.environ.get("MODEL", "").strip() or auto_alias
    print(f"[model] GGUF Path:    {gguf_path}")
    print(f"[model] Model Alias:  {model_alias}")

    gpu_name, gpu_vram = _detect_gpu()
    default_ctx = 32768 if gpu_vram >= 22000 else (16384 if gpu_vram >= 14000 else 8192)
    ctx_size = int(os.environ.get("CTX_SIZE", str(default_ctx)) or str(default_ctx))
    ngl = int(os.environ.get("GPU_LAYERS", "99" if gpu_vram > 0 else "0"))
    print(f"[gpu]   {gpu_name} ({gpu_vram} MiB) | ctx={ctx_size} | ngl={ngl}" + (f" | n_cpu_moe={n_cpu_moe}" if n_cpu_moe else ""))

    local_ip = _detect_lan_ip(bind_host)
    print(f"[net]   Bind={bind_host}:{port} | Server LAN IP={local_ip}")
    _check_windows_proxy_warning(local_ip, port)

    _configure_windows_firewall(port, sys.executable, local_ip)
    _clean_stale_ports([port, llama_port], ("python", "llama-server"))

    # Probe llama-server --help so optional flags only get passed when supported by this build
    help_txt = ""
    try:
        help_txt = subprocess.run([llama_exe, "--help"], capture_output=True, text=True, errors="ignore", timeout=10).stdout
    except Exception:
        pass

    args = [
        llama_exe,
        "-m", gguf_path,
        "--alias", model_alias,
        "--host", "127.0.0.1",
        "--port", str(llama_port),
        "--jinja",
        "-c", str(ctx_size),
        "-np", "1",
        "-ngl", str(ngl),
    ]
    if "--no-webui" in help_txt:
        args.append("--no-webui")
    if n_cpu_moe and "--n-cpu-moe" in help_txt:
        if "--fit" in help_txt:
            args += ["--fit", "off"]
        args += ["--n-cpu-moe", n_cpu_moe]
    elif "--fit" in help_txt:
        args += ["--fit", "on"]
    if "--load-mode" in help_txt:
        args += ["--load-mode", "mmap"]
    if "--lazy-mode" in help_txt:
        args += ["--lazy-mode", "on"]
    if "--flash-attn" in help_txt:
        args += ["--flash-attn", "on"]
    if "--cache-type-k" in help_txt:
        args += ["--cache-type-k", "q8_0", "--cache-type-v", "q8_0"]
    want_engram = engram_offload == "on" or (engram_offload == "auto" and "qwen4" in os.path.basename(gguf_path).lower())
    if want_engram and ("-ot" in help_txt or "--override-tensor" in help_txt):
        args += ["-ot", "per_layer_token_embd=CPU"]
    if thinking_mode == "off":
        if "--reasoning-budget" in help_txt:
            args += ["--reasoning-budget", "0"]
        if "--reasoning " in help_txt or "--reasoning," in help_txt:
            args += ["--reasoning", "off"]

    print(f"[llama] Starting llama-server on 127.0.0.1:{llama_port} (log: {llama_log})...")
    creation_flags = 0x00000200 if os.name == "nt" else 0
    log_fp = open(llama_log, "wb")
    llama_proc = subprocess.Popen(args, stdout=log_fp, stderr=subprocess.STDOUT, creationflags=creation_flags)
    print(f"[llama] Started PID {llama_proc.pid} — waiting for weights to load...", flush=True)

    try:
        ready = False
        for i in range(180):
            if llama_proc.poll() is not None:
                print(f"[error] llama-server (PID {llama_proc.pid}) exited unexpectedly (code {llama_proc.returncode}).")
                try:
                    log_fp.flush()
                    lines = open(llama_log, encoding="utf-8", errors="replace").readlines()[-30:]
                    print("".join(lines))
                except Exception:
                    pass
                return 1
            try:
                st, body = _http_get(f"http://127.0.0.1:{llama_port}/health", timeout=3.0)
                if st == 200 and "ok" in body.lower():
                    print(f"[llama] Ready in {i * 2}s -> {body.strip()}", flush=True)
                    ready = True
                    break
            except Exception:
                pass
            if i > 0 and i % 5 == 0:
                print(f"[llama] Still loading model weights ({i * 2}s)...", flush=True)
            time.sleep(2.0)

        if not ready:
            print(f"[error] Timed out waiting for llama-server on port {llama_port}. Check {llama_log}")
            return 1

        print(f"[llama] Warming up {model_alias}...", flush=True)
        _, wdata = _http_post_json(
            f"http://127.0.0.1:{llama_port}/v1/chat/completions",
            {
                "model": model_alias,
                "messages": [{"role": "user", "content": "Reply OK"}],
                "max_tokens": 8,
                "temperature": 0.0,
                "chat_template_kwargs": {"enable_thinking": False},
            },
            timeout=240.0,
        )
        reply = (wdata["choices"][0]["message"].get("content") or "").strip()[:40]
        print(f"[llama] Warmup OK -> {reply!r}", flush=True)

        return _run_proxy_foreground(
            upstream_url=f"http://127.0.0.1:{llama_port}",
            upstream_backend="llamacpp",
            bind_host=bind_host,
            port=port,
            model_alias=model_alias,
            thinking_mode=thinking_mode,
            api_key=api_key,
            local_ip=local_ip,
            engine_label="Qwen4",
        )
    finally:
        print(f"[shutdown] Stopping llama-server (PID {llama_proc.pid})...", flush=True)
        try:
            llama_proc.terminate()
            llama_proc.wait(timeout=5)
        except Exception:
            try:
                llama_proc.kill()
            except Exception:
                pass
        try:
            log_fp.close()
        except Exception:
            pass


def launch_ollama(arg_model: str) -> int:
    bind_host = os.environ.get("BIND_HOST", "0.0.0.0").strip() or "0.0.0.0"
    port = int(os.environ.get("PORT", "5000") or "5000")
    model = (arg_model or os.environ.get("MODEL") or "qwen3.5:9b").strip()
    thinking_mode = os.environ.get("THINKING_MODE", "off").strip().lower() or "off"
    api_key = os.environ.get("API_KEY", "").strip()

    print("=" * 72)
    print(f" Booting Ollama ({model}) + APEX AI Report Server (End-to-End)")
    print("=" * 72)
    print(f"[check] Python: {sys.executable}")

    ollama_exe = shutil.which("ollama") or shutil.which("ollama.exe")
    if not ollama_exe:
        print("[error] ollama not found on PATH. Install from https://ollama.com/download/windows")
        return 1
    print(f"[check] Ollama: {ollama_exe}")

    gpu_name, gpu_vram = _detect_gpu()
    default_ctx = 32768 if gpu_vram >= 22000 else (16384 if gpu_vram >= 14000 else 8192)
    ollama_ctx = int(os.environ.get("OLLAMA_CONTEXT_LENGTH", str(default_ctx)) or str(default_ctx))
    print(f"[gpu]   {gpu_name} ({gpu_vram} MiB) | OLLAMA_CONTEXT_LENGTH={ollama_ctx}")

    local_ip = _detect_lan_ip(bind_host)
    print(f"[net]   Bind={bind_host}:{port} | Server LAN IP={local_ip}")
    _check_windows_proxy_warning(local_ip, port)

    _configure_windows_firewall(port, sys.executable, local_ip)
    _clean_stale_ports([port], ("python",))

    ollama_env = os.environ.copy()
    ollama_env["OLLAMA_HOST"] = "127.0.0.1:11434"
    ollama_env["OLLAMA_CONTEXT_LENGTH"] = str(ollama_ctx)
    ollama_env["OLLAMA_NUM_PARALLEL"] = "1"
    ollama_env["OLLAMA_FLASH_ATTENTION"] = "1"
    ollama_env["OLLAMA_KV_CACHE_TYPE"] = "q8_0"
    ollama_env["OLLAMA_KEEP_ALIVE"] = "-1"

    try:
        _http_get("http://127.0.0.1:11434/api/tags", timeout=2.0)
        print("[ollama] Service is already online on 127.0.0.1:11434.")
    except Exception:
        print("[ollama] Starting Ollama service on 127.0.0.1:11434...")
        olog = os.path.join(os.environ.get("TEMP", "/tmp"), "ollama_server.log")
        creation_flags = 0x00000200 if os.name == "nt" else 0
        subprocess.Popen([ollama_exe, "serve"], env=ollama_env, stdout=open(olog, "wb"), stderr=subprocess.STDOUT, creationflags=creation_flags)
        ready = False
        for _ in range(30):
            time.sleep(1.0)
            try:
                _http_get("http://127.0.0.1:11434/api/tags", timeout=2.0)
                ready = True
                break
            except Exception:
                pass
        if not ready:
            print(f"[error] Ollama failed to start on 127.0.0.1:11434. Check {olog}")
            return 1

    show_rc = subprocess.run([ollama_exe, "show", model], capture_output=True).returncode
    if show_rc == 0:
        print(f"[ollama] Model '{model}' found in local cache (skipping download).")
    else:
        print(f"[ollama] Pulling '{model}'...")
        if subprocess.run([ollama_exe, "pull", model]).returncode != 0:
            print(f"[error] Failed to pull Ollama model '{model}'.")
            return 1

    print(f"[ollama] Warming up '{model}'...", flush=True)
    _, wdata = _http_post_json(
        "http://127.0.0.1:11434/v1/chat/completions",
        {
            "model": model,
            "messages": [{"role": "user", "content": "Reply OK"}],
            "max_tokens": 8,
            "think": False,
            "stream": False,
        },
        timeout=240.0,
    )
    reply = (wdata["choices"][0]["message"].get("content") or "").strip()[:40]
    print(f"[ollama] Warmup OK -> {reply!r}", flush=True)

    return _run_proxy_foreground(
        upstream_url="http://127.0.0.1:11434",
        upstream_backend="ollama",
        bind_host=bind_host,
        port=port,
        model_alias=model,
        thinking_mode=thinking_mode,
        api_key=api_key,
        local_ip=local_ip,
        engine_label=f"Ollama ({model})",
    )


def main() -> int:
    mode = (sys.argv[1] if len(sys.argv) > 1 else "qwen4").strip().lower()
    arg = sys.argv[2] if len(sys.argv) > 2 else ""
    if mode in ("qwen4", "llamacpp", "llama"):
        return launch_qwen4(arg)
    if mode == "ollama":
        return launch_ollama(arg)
    print(f"[error] Unknown launcher mode: {mode}. Use 'qwen4' or 'ollama'.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
