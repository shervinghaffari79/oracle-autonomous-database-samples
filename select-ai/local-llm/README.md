# Local Qwen3.5-9B SQL & AI Assistant (T4 / L4 GPU)

Run **Qwen3.5-9B** locally on an **NVIDIA T4 (16 GB)** or **NVIDIA L4 (24 GB)** GPU to query your **real Oracle Database** (or the built-in MovieStream sample database) in plain English with automatic **SQL generation**, **ReAct agent tools**, and **all 9 chart types** (`bar`, `horizontalBar`, `line`, `pie`, `doughnut`, `polarArea`, `radar`, `scatter`, `bubble`).

---

## Launch on Windows Server (`cmd.exe`, Port 5000, No API Key Needed)

### 1. Prerequisites
- NVIDIA GPU driver for your T4 or L4 (`nvidia-smi` works)
- **Python 3.10+** on `PATH`
- **Ollama for Windows** ([ollama.com/download/windows](https://ollama.com/download/windows))
- For connecting to a **real Oracle Database**:
  ```cmd
  pip install oracledb
  ```
  *(Pure-Python thin mode — **no Oracle Instant Client** required. Works with Oracle 19c, 21c, 23ai/26ai, Express, and Autonomous Database.)*

### 2. Clone & Allow Port 5000 (Admin `cmd.exe`)
```cmd
git clone https://github.com/shervinghaffari79/oracle-autonomous-database-samples.git
cd oracle-autonomous-database-samples
netsh advfirewall firewall add rule name="Local LLM SQL UI (TCP 5000)" dir=in action=allow protocol=TCP localport=5000
```

### 3. Start the Server (`cmd.exe`)
```cmd
select-ai\local-llm\start_windows_server.bat
```
- **No API key required** on your local network — it opens directly with no login screen.
- Exposes the UI and OpenAI-compatible API on `0.0.0.0:5000` (check your server IP with `ipconfig`, or bind to one specific IP with `set BIND_HOST=192.168.1.50` before running).
- Open from any browser on your LAN: **`http://<LOCAL_SERVER_IP>:5000/`**

---

## Connecting to a Real Oracle Database

### Option 1: Directly in the Web UI (Easiest — Works with Any Oracle DB)
1. Install the thin driver once on the Windows Server:
   ```cmd
   pip install oracledb
   ```
2. Open `http://<LOCAL_SERVER_IP>:5000/` and click **Connect Oracle DB** in the top bar.
3. Enter your **Username**, **Password**, and **DSN**:
   - **On-prem / VM / Oracle Free / 19c / 21c / 23ai:** `192.168.1.100:1521/FREEPDB1` (or `host:1521/orclpdb1`)
   - **Oracle Autonomous Database (TLS / Wallet-less):** copy the TLS connect string from OCI Console → Database Connection
   - **Oracle Autonomous Database (mTLS Wallet):** enter the TNS alias (e.g. `myadb_high`) and your extracted **Wallet Directory** path (e.g. `C:\oracle\wallet`)
4. Click **Connect** — the server automatically discovers your Oracle schema tables & views (`ALL_TABLES`, `ALL_VIEWS`, `ALL_TAB_COLUMNS`) and switches to **Oracle SQL** (`FETCH FIRST N ROWS ONLY`).

You can also auto-connect at startup in `cmd.exe`:
```cmd
set ORACLE_USER=HR
set ORACLE_PASSWORD=your_password
set ORACLE_DSN=192.168.1.100:1521/FREEPDB1
select-ai\local-llm\start_windows_server.bat
```

### Option 2: Inside Oracle Autonomous Database (`DBMS_CLOUD_AI` Select AI)
If you want `SELECT AI ...` directly inside cloud Oracle Autonomous Database, put an HTTPS (TLS port 443) reverse proxy (e.g. Caddy, IIS ARR, or `cloudflared tunnel --url http://127.0.0.1:5000`) in front of port `5000`, set an optional `set API_KEY=your-chosen-secret`, and run:
1. Update [`select-ai/sql/config.sql`](../sql/config.sql):
   ```sql
   define AI_PROVIDER='local'
   define AI_ENDPOINT='<your-https-host>'
   define AI_KEY='<your-chosen-secret>'
   define AI_MODEL='qwen3.5:9b'
   define AI_EMBEDDING_MODEL='database:ALL_MINILM_L12_V2'
   define AI_PRIVATE_TARGET='false'  -- 'true' for VCN Private Endpoint
   ```
2. Run `@select-ai/sql/select-ai-admin-enable.sql` (as `ADMIN`) and `@select-ai/sql/select-ai-create-profile.sql` (as your schema user).

---

## Run at Boot on Windows Server (`cmd.exe`)
```cmd
schtasks /Create /TN "LocalSQLAI-Qwen35" /SC ONSTART /RU SYSTEM /RL HIGHEST /F /TR "cmd.exe /c \"C:\path\to\oracle-autonomous-database-samples\select-ai\local-llm\start_windows_server.bat\""
schtasks /Run /TN "LocalSQLAI-Qwen35"
```

---

## GPU Sizing (Qwen3.5-9B)

| GPU | VRAM | Backend (`ollama`, default) | Default Context |
| --- | --- | --- | --- |
| **NVIDIA T4** | 16 GB | `qwen3.5:9b` (~6.6 GB VRAM, `q8_0` KV cache) | `8,192` |
| **NVIDIA L4** | 24 GB | `qwen3.5:9b` (~7.1 GB VRAM, `q8_0` KV cache) | `32,768` |

*(Linux/Colab scripts [`server_setup.sh`](server_setup.sh) and [`deploy_colab.sh`](deploy_colab.sh) also support `BACKEND=vllm`.)*
