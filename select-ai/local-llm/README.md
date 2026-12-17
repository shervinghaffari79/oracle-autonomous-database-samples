# Local Qwen4-35B-A3B / Qwen3.5 AI Interactive Report & SQL System (T4 / L4 GPU)

Run **Qwen4-35B-A3B** (~57B total parameters: 35B MoE / 3B active + 20.5B Engram table lazily offloaded via mmap) — or **Apex-35B-V1.0** / **Qwen3.5-9B** — locally on an **NVIDIA T4 (16 GB)** or **NVIDIA L4 (24 GB)** GPU with a built-in **Interactive Report + Search with AI** web UI (Persian RTL & English LTR) connected to your **real Oracle Database**, any **SQLite `.db` file**, or the 3 built-in real-world databases (`Core ERP FA`, `Enterprise ERP`, `MovieStream`).

### Key Capabilities
- **Search with AI + Row Search + Column Pills:** Ask in Persian or English (e.g., *"آنهایی که نام فارسی دارند را بصورت لیست نمایش بده"*, *"بصورت نمودار دایره ای نمایش بده و شماره صفحه را هم نمایش بده"*, *"نمودار میله ای هم"*) or click `Row Search` / any column pill for instant scoped search.
- **Ambiguity Detection & Interactive Clarification:** When a query is underspecified (e.g., *"show a chart"*, *"فیلتر بر اساس وضعیت"*, or ambiguous column/table references), the agent inspects live schema & distinct values and renders a **Clarification Card** with clickable options instead of guessing blindly.
- **Verifiable Output Attribution & Provenance:** Every AI answer displays a deterministic provenance strip (`✓ Verified on DB` / `✓ Verified (SQL Repaired)` / `? Clarification Needed` / `✓ Grounded in Docs`) with DB engine, queried table(s), verified row count, explicit assumptions, expandable **Trace** steps, and copyable **SQL** drawer.
- **Live Removable Filter Chips:** AI commands and manual filters create toggleable, removable filter chips (e.g. `نام فارسی تهی نباشد ×`) applied live to both the table and chart.
- **Report ↔ Chart Tabs & Edit Chart (`ویرایش نمودار`):** Switch between `گزارش` (`Report`) and `نمودار ×` (`Chart ×`), customize chart type (**all 9 types**: `pie`, `bar`, `horizontalBar`, `line`, `doughnut`, `polarArea`, `radar`, `scatter`, `bubble`), label/value columns, aggregation (`COUNT`/`SUM`/`AVG`/`MIN`/`MAX`), and optional **extra detail columns** (e.g., `PAGE_NUMBER`).
- **Saved Reports, Column Sorting, Column Picker, Pagination, & Exports:** Save custom report views (`1. گزارش اصلی`), sort any column, pick visible columns, inspect generated SQL, and export CSV/JSON/PNG.
- **Slide-Over AI Assistant Drawer:** Multi-step ReAct Agent (`distinct_values_check`, `range_values_check`, `execute_sql`, `generate_chart`, `ask_clarification`) with multi-turn memory, 1-shot SQL self-repair, inline charts, and local RAG citations.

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

## Google Colab One-Command Deployment (`colab` CLI)

Deploy **Qwen4-35B-A3B** with Engram lazy-mmap offloading, **customizable GGUF weights path**, and a public HTTPS tunnel (Cloudflare Quick Tunnel with automatic Pinggy fallback):

```bash
# Tesla T4 (16 GB VRAM): Qwen4-35B-A3B UD-IQ2_XS (~12.3 GB VRAM, ~45 tok/s)
./select-ai/local-llm/deploy_colab.sh --gpu T4 --no-auth

# Tesla T4 (16 GB VRAM): Qwen4-35B-A3B UD-IQ2_XXS (~11.2 GB VRAM, ~4.1 GB headroom)
./select-ai/local-llm/deploy_colab.sh --gpu T4 --quant UD-IQ2_XXS --no-auth

# Custom local GGUF weights path (skips Hugging Face download; supports single or split GGUF)
./select-ai/local-llm/deploy_colab.sh --gpu T4 \
  --model-path /content/custom-weights/qwen4/Qwen4-35B-A3B-UD-IQ2_XXS-00001-of-00002.gguf --no-auth

# Custom direct GGUF URL or custom download directory
./select-ai/local-llm/deploy_colab.sh --gpu T4 \
  --model-dir /content/drive/MyDrive/models --quant UD-IQ2_XS --no-auth

# NVIDIA L4 (24 GB VRAM): Qwen4-35B-A3B UD-IQ4_XS (~20.5 GB VRAM)
./select-ai/local-llm/deploy_colab.sh --gpu L4 --no-auth

# NVIDIA L4 (24 GB VRAM) via Ollama: Apex-35B-V1.0 (~19.0 GB VRAM, ~69 tok/s)
./select-ai/local-llm/deploy_colab.sh --gpu L4 --backend ollama \
  --model hf.co/Apexintelligence-AI/Apex-35B-V1.0-GGUF:IQ4_XS --no-auth

# Legacy Qwen3.5-9B via Ollama on T4
./select-ai/local-llm/deploy_colab.sh --gpu T4 --backend ollama --model qwen3.5:9b
```

### Real Local Oracle Database 23ai Free for Testing (Docker)
Spin up a free, real **Oracle AI Database 23ai Free** instance locally (ARM64 & x86_64) in seconds and connect from the Web UI's **Connect DB → Oracle Database** tab (`DEMO` / `DemoPass123` / `127.0.0.1:1521/FREEPDB1`):
```bash
docker run -d --name oracle-23ai-free -p 127.0.0.1:1521:1521 \
  -e ORACLE_PASSWORD=OracleFreePass123 \
  -e APP_USER=DEMO -e APP_USER_PASSWORD=DemoPass123 \
  gvenzl/oracle-free:23-slim-faststart
```

---

## GPU Sizing & Supported Local Models

| Model | GPU | Backend | Quant / Config | VRAM Used | Default Context |
| --- | --- | --- | --- | --- | --- |
| **Qwen4-35B-A3B** (57B total w/ 20.5B Engram) | **NVIDIA T4** (16 GB) | `llamacpp` (default) | `UD-IQ2_XXS` (or `UD-IQ2_XS`) + `-ot per_layer_token_embd=CPU --load-mode mmap --lazy-mode on` | ~11.2 GB / ~12.3 GB | `16,384` |
| **Qwen4-35B-A3B** (57B total w/ 20.5B Engram) | **NVIDIA L4** (24 GB) | `llamacpp` (default) | `UD-IQ4_XS` + Engram lazy-mmap on CPU/SSD | ~20.5 GB | `32,768` |
| **Apex-35B-V1.0** (35B MoE / 3B active) | **NVIDIA L4** (24 GB) | `ollama` | `hf.co/Apexintelligence-AI/Apex-35B-V1.0-GGUF:IQ4_XS` | ~19.0 GB | `16,384` |
| **Qwen3.5-9B** | **NVIDIA T4** (16 GB) | `ollama` | `qwen3.5:9b` (`q8_0` KV cache) | ~6.6 GB | `8,192` |
| **Qwen3.5-9B** | **NVIDIA L4** (24 GB) | `ollama` / `vllm` | `qwen3.5:9b` (`q8_0` KV cache) or vLLM FP8 | ~7.1 GB / ~11 GB | `32,768` |

---

## End-to-End Verification

Run the multi-database end-to-end suite (Persian Core ERP, Enterprise Commerce & HR, optional external SQLite `.db` such as Chinook, and MovieStream Agent/RAG) against any live server:

```bash
python3 select-ai/local-llm/test_interactive_report_e2e.py \
  --base-url http://<SERVER_IP>:5000 \
  --chinook-path /path/to/Chinook.sqlite
```

