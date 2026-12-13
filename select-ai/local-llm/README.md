# Running Local / Self-Hosted Qwen3.5-9B with Oracle Autonomous Database Select AI

This directory provides an end-to-end GPU server setup for serving **Qwen3.5-9B** (Apache 2.0) on an **NVIDIA T4 (16 GB)** or **NVIDIA L4 (24 GB)** GPU, along with a built-in **Ask Oracle Select AI Chatbot** (APEX-style live UI) and updated Oracle Select AI SQL/R scripts.

## Architecture

```text
Browser / Oracle Autonomous AI Database (DBMS_CLOUD_AI / DBMS_CLOUD_AI_AGENT)
        │  HTTP (LAN port 5000) or HTTPS (TLS port 443 for Cloud ADB)
        │  Authorization: Bearer <AI_KEY>
        ▼
openai_auth_proxy.py  (Port 5000 on Windows Server / Port 8000 behind TLS)
  ├── GET  /                  -> Ask Oracle APEX-style Web UI (apex_ui.html)
  ├── *    /api/ui/*          -> Live MovieStream NL2SQL, 50-chunk RAG, ReAct Agent, 9 Charts
  ├── GET  /health            -> Unauthenticated readiness check
  └── *    /v1/chat/completions -> Bearer-authenticated OpenAI-compatible proxy (thinking guard)
        │  HTTP 127.0.0.1:11434 (Ollama) or 127.0.0.1:8001 (vLLM)
        ▼
Qwen3.5-9B on NVIDIA T4 (16 GB) or L4 (24 GB)
```

## T4 vs. L4 GPU Sizing Matrix (Qwen3.5-9B)

| GPU | VRAM / Arch | Recommended Default (`BACKEND=ollama`) | High-Throughput (`BACKEND=vllm`) | Default Context |
| --- | --- | --- | --- | --- |
| **NVIDIA T4** | 16 GB · Turing (`sm_75`, no BF16/FP8) | `qwen3.5:9b` (Q4_K_M ~6.6 GB VRAM, `q8_0` KV cache) | `Qwen/Qwen3.5-9B` (`--dtype half --quantization bitsandbytes --language-model-only`) | `8,192` |
| **NVIDIA L4** | 24 GB · Ada (`sm_89`, native BF16 + FP8) | `qwen3.5:9b` (Q4_K_M ~7.1 GB VRAM, `q8_0` KV cache) | `Qwen/Qwen3.5-9B` (`--dtype bfloat16 --quantization fp8 --language-model-only`, ~11 GB) | `32,768` |

> **Why `THINKING_MODE=off` by default?**
> Qwen3.5-9B enables chain-of-thought reasoning (`<think>...</think>`) by default. For Oracle Select AI NL2SQL (`SELECT AI showsql/runsql`), disabling thinking reduces latency and guarantees clean SQL output without `<think>` tags leaking into execution. You can toggle `Thinking Mode` live in the **AI Profile Builder** or via `THINKING_MODE=on`.

## Supported Features in the Built-In Ask Oracle APEX-Style UI

- **4 Modes:** `NL2SQL`, `AGENT` (ReAct multi-step tool calling), `RAG` (50 chunks indexed from `select-ai/sql/support-site/*.html`), and `CHAT`.
- **All 9 Chart Types** (auto-inferred from prompts, callable via the Agent's `generate_chart` tool, and switchable live on every chart card with `PNG` & `JSON` export):
  - `bar`, `horizontalBar`, `line`, `pie`, `doughnut`, `polarArea`, `radar`, `scatter`, `bubble`
- **4 Registered Agent Tools (`NL2SQL_DATA_RETRIEVAL_TEAM`):** `distinct_values_check`, `range_values_check`, `execute_sql`, `generate_chart`.
- **AI Profile Builder & Schema/RAG Explorer:** Inspect and tune runtime settings, copy ready-to-run `DBMS_CLOUD_AI.CREATE_PROFILE` SQL, and preview all 6 MovieStream tables and 50 RAG chunks.

## Files

| File | Purpose |
| --- | --- |
| `start_windows_server.ps1` | One-command Windows Server PowerShell launcher exposing the Ask Oracle UI & OpenAI API on port `5000` over your local server IP. |
| `server_setup.sh` | Linux GPU server bootstrap (auto-detects T4 vs L4, runs Ollama or vLLM + proxy + `cloudflared`/`localhost.run`/`caddy` HTTPS). |
| `openai_auth_proxy.py` | Zero-dependency Python 3 server providing Bearer auth, Qwen3.5 thinking guard, OpenAI `/v1/*` proxy, and the Ask Oracle UI at `/`. |
| `apex_backend.py` | Local MovieStream SQLite DB (6 tables), 50-chunk support-site RAG retriever, ReAct agent loop, and 9-type chart builder. |
| `apex_ui.html` | Self-contained Ask Oracle Select AI APEX-style web UI (zero external CDNs, HiDPI Canvas charts). |
| `verify_endpoint.py` | End-to-end validator testing `/health`, 401 auth rejection, `/v1/models`, chat, Oracle `MOVIESTREAM` NL2SQL, and agent tool calling. |
| `demo_e2e_select_ai.py` | CLI standalone end-to-end sample harness (no cloud ADB required). |
| `deploy_colab.sh` | One-command Google Colab T4/L4 GPU deployment using [`google-colab-cli`](https://github.com/googlecolab/google-colab-cli). |

---

## Option A: Launch on Windows Server (Port 5000 on Local Server IP)

### 1. Prerequisites on Windows Server
1. **NVIDIA GPU Driver** installed for your T4 or L4 (`nvidia-smi` should list your GPU).
2. **Python 3.10+** installed and on `PATH` ([python.org](https://www.python.org/downloads/windows/)). Zero `pip install` packages are required for the proxy or UI.
3. **Ollama for Windows** installed ([ollama.com/download/windows](https://ollama.com/download/windows)).

### 2. Clone the Repository
```powershell
git clone https://github.com/shervinghaffari79/oracle-autonomous-database-samples.git
cd oracle-autonomous-database-samples
```

### 3. Open Inbound Port 5000 in Windows Defender Firewall
Run once in an **Administrator PowerShell**:
```powershell
New-NetFirewallRule `
  -DisplayName "Ask Oracle Select AI Local LLM (TCP 5000)" `
  -Direction Inbound `
  -Protocol TCP `
  -LocalPort 5000 `
  -Action Allow
```
*(Or pass `-OpenFirewall` to `start_windows_server.ps1` from an Administrator PowerShell.)*

### 4. Start the Server on Port 5000 (All Interfaces / Local Server IP)
```powershell
# Allow script execution for this session (if restricted by default policy)
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass

# Bind to 0.0.0.0:5000 (accessible via your Windows Server's LAN IP, e.g. http://192.168.1.50:5000)
.\select-ai\local-llm\start_windows_server.ps1 -Port 5000 -ApiKey "sk-local-replace-with-strong-key"
```

To bind to **one specific local server IP** instead of `0.0.0.0`:
```powershell
.\select-ai\local-llm\start_windows_server.ps1 -BindHost "192.168.1.50" -Port 5000 -ApiKey "sk-local-replace-with-strong-key"
```

### 5. Access & Verify from Any Machine on Your Network
Find your Windows Server IP with `(Get-NetIPAddress -AddressFamily IPv4).IPAddress` (also printed by the script):

- **Ask Oracle APEX-style Web UI:** `http://<LOCAL_SERVER_IP>:5000/`
  - Username: `askoracleadmin`
  - API Key: the `ApiKey` you configured (or auto-generated key printed at startup)
- **Health Check:** `http://<LOCAL_SERVER_IP>:5000/health`
- **OpenAI-Compatible Base URL:** `http://<LOCAL_SERVER_IP>:5000/v1`
- **Automated End-to-End Verification:**
  ```powershell
  python .\select-ai\local-llm\verify_endpoint.py `
    --base-url "http://<LOCAL_SERVER_IP>:5000" `
    --api-key "sk-local-replace-with-strong-key" `
    --model "qwen3.5:9b"
  ```

### 6. Manual PowerShell Startup (Without the Helper Script)
If you prefer starting each component manually in PowerShell:
```powershell
# 1. Keep Ollama bound to localhost only so all external traffic passes through Bearer auth
$env:OLLAMA_HOST = "127.0.0.1:11434"
$env:OLLAMA_CONTEXT_LENGTH = "32768"   # Use 8192 for T4 (16 GB), 32768 for L4 (24 GB)
$env:OLLAMA_NUM_PARALLEL = "1"
$env:OLLAMA_FLASH_ATTENTION = "1"
$env:OLLAMA_KV_CACHE_TYPE = "q8_0"
$env:OLLAMA_KEEP_ALIVE = "-1"
Start-Process ollama -ArgumentList "serve" -WindowStyle Hidden
ollama pull qwen3.5:9b

# 2. Start the authenticated proxy + Ask Oracle UI on <LOCAL_SERVER_IP>:5000
$env:UPSTREAM_URL = "http://127.0.0.1:11434"
$env:UPSTREAM_BACKEND = "ollama"
$env:PROXY_HOST = "0.0.0.0"            # Or specific IP e.g. "192.168.1.50"
$env:PROXY_PORT = "5000"
$env:DEFAULT_MODEL = "qwen3.5:9b"
$env:THINKING_MODE = "off"
$env:API_KEY = "sk-local-replace-with-strong-key"
python .\select-ai\local-llm\openai_auth_proxy.py
```

### 7. Run Persistently at Boot on Windows Server (Scheduled Task)
To keep the server running after you sign out of RDP, register a startup task in an **Administrator PowerShell**:
```powershell
$Action = New-ScheduledTaskAction `
  -Execute "powershell.exe" `
  -Argument '-NoProfile -ExecutionPolicy Bypass -File "C:\path\to\oracle-autonomous-database-samples\select-ai\local-llm\start_windows_server.ps1" -Port 5000 -ApiKey "sk-local-replace-with-strong-key"'
$Trigger = New-ScheduledTaskTrigger -AtStartup
$Principal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest
Register-ScheduledTask -TaskName "AskOracleSelectAI-Qwen35" -Action $Action -Trigger $Trigger -Principal $Principal -Force
Start-ScheduledTask -TaskName "AskOracleSelectAI-Qwen35"
```

### 8. Connecting Cloud Oracle Autonomous Database to Your Windows Server
Browser/LAN clients can use `http://<LOCAL_SERVER_IP>:5000` directly. However, **Oracle Autonomous Database `DBMS_CLOUD_AI` requires HTTPS (TLS on port 443) with a trusted CA certificate**. Put a TLS reverse proxy in front of port `5000`:
- **Private VCN / VPN / FastConnect:** Run **Caddy** or **IIS ARR** on port `443` forwarding to `127.0.0.1:5000` (with a CA-signed internal/public cert), and set `define AI_PRIVATE_TARGET='true'` in `select-ai/sql/config.sql`.
- **Dev / Quick HTTPS Tunnel:** Run `cloudflared tunnel --url http://127.0.0.1:5000` on Windows Server and paste the resulting `*.trycloudflare.com` hostname into `select-ai/sql/config.sql`.

---

## Option B: One-Command Deploy on Google Colab (T4 or L4)

```bash
uv tool install google-colab-cli

# Authenticate once (headless Linux/macOS)
gcloud auth application-default login --no-launch-browser \
  --scopes=openid,https://www.googleapis.com/auth/cloud-platform,https://www.googleapis.com/auth/userinfo.email,https://www.googleapis.com/auth/colaboratory

# Deploy on NVIDIA L4 (24 GB, 32K context) or T4 (16 GB, 8K context)
./select-ai/local-llm/deploy_colab.sh --gpu L4 --session qwen35-l4
./select-ai/local-llm/deploy_colab.sh --gpu T4 --session qwen35-t4

# Stop when finished to save compute units
colab --auth adc stop -s qwen35-l4
```

---

## Option C: Linux / OCI GPU VM (Private Endpoint)

For production Linux deployments inside a private VCN (see [`terraform/adb_from_subnet_private_endpoint`](../../terraform/adb_from_subnet_private_endpoint/README.md)):

```bash
# Behind Caddy HTTPS termination on port 443:
TLS_MODE=caddy PUBLIC_HOST=llm.internal.example.com BACKEND=ollama ./select-ai/local-llm/server_setup.sh

# Or with vLLM FP8 on L4:
TLS_MODE=caddy PUBLIC_HOST=llm.internal.example.com BACKEND=vllm ./select-ai/local-llm/server_setup.sh
```

---

## Connecting Oracle Autonomous Database Select AI

1. Copy your server settings into [`select-ai/sql/config.sql`](../sql/config.sql):
   ```sql
   define AI_PROVIDER='local'
   define AI_PROFILE_NAME='qwen35_local'
   define AI_CREDENTIAL_NAME='AI_CRED'
   define AI_ENDPOINT='<your-https-host-without-https-prefix>'
   define AI_KEY='<your-bearer-api-key>'
   define AI_MODEL='qwen3.5:9b'
   define AI_EMBEDDING_MODEL='database:ALL_MINILM_L12_V2'
   define AI_PRIVATE_TARGET='false'  -- set 'true' for VCN Private Endpoint
   ```
2. As `ADMIN`, grant outbound HTTPS port 443 ACL access:
   ```sql
   @select-ai/sql/select-ai-admin-enable.sql
   ```
3. As your schema user (`moviestream`), create the credential and Select AI profile:
   ```sql
   @select-ai/sql/select-ai-create-profile.sql
   ```
4. Test Select AI:
   ```sql
   EXEC DBMS_CLOUD_AI.SET_PROFILE('qwen35_local');
   SELECT AI SHOWSQL what are our top 5 genres by total streams;
   SELECT AI what are our top 5 genres by total streams;
   ```
5. **RAG with 100% local embeddings:** Load an in-database ONNX embedding model (`ALL_MINILM_L12_V2` or `MULTILINGUAL_E5_SMALL`), then run [`select-ai/sql/select-ai-rag.sql`](../sql/select-ai-rag.sql).
6. **Select AI Agents & Ask Oracle APEX:** Pass `qwen35_local` as `&AI_PROFILE_NAME` when running any `*_agent.sql` in `autonomous-ai-agents/`, or select `qwen35_local` in the Ask Oracle APEX Settings screen.
