#!/usr/bin/env bash
# End-to-end Local LLM server bootstrap for Interactive Report UI & Oracle Select AI.
# Supports NVIDIA T4 (16 GB) and NVIDIA L4 (24 GB) GPUs (as well as A100/H100).
#
# Default configuration: Qwen4-35B-A3B (~57B total params: 35B MoE + 20.5B Engram table)
# via llama-server with Engram lazy-mmap offloading so the full 35B MoE fits on a T4 GPU:
#   - T4 (16 GB VRAM): UD-IQ2_XS (12.95 GB core on GPU + 11.52 GB Engram mmap on CPU/SSD)
#   - L4 (24 GB VRAM): UD-IQ4_XS (20.52 GB core on GPU + 11.52 GB Engram mmap on CPU/SSD)
#
# Environment variables (all optional):
#   BACKEND         llamacpp (default, Qwen4-35B-A3B w/ Engram offload) | ollama | vllm
#   MODEL_PATH      Custom path to an existing local .gguf file (single or split *-00001-of-*.gguf)
#                   When set and present on disk, skips Hugging Face download completely.
#   MODEL_URL       Optional direct URL to download a single custom .gguf file into MODEL_DIR
#   MODEL_DIR       Directory for downloaded GGUF weights (default: /content/models/qwen4-35b-a3b)
#   HF_REPO         Hugging Face GGUF repo for llamacpp (default: unsloth/Qwen4-35B-A3B-GGUF)
#   QWEN4_QUANT     Unsloth Qwen4 quant for llamacpp (default: UD-IQ2_XS on T4, UD-IQ4_XS on L4+)
#                   T4-friendly options: UD-IQ1_M, UD-IQ2_XXS, UD-IQ2_XS, UD-IQ2_S
#   ENGRAM_OFFLOAD  auto (default: offloads per_layer_token_embd=CPU for Qwen4) | on | off
#   MODEL           Model alias/tag (llamacpp: auto from filename/quant | ollama: qwen3.5:9b | vllm: Qwen/Qwen3.5-9B)
#   API_KEY         Bearer token for Oracle DBMS_CLOUD_AI (auto-generated unless NO_AUTH=1)
#   NO_AUTH         Set to 1 to disable Bearer auth for open public UI testing
#   PROXY_PORT      Local OpenAI-compatible proxy port (default: 8000)
#   THINKING_MODE   off (default, recommended for NL2SQL & UI) | on
#   TLS_MODE        auto (cloudflared -> pinggy -> localhostrun) | cloudflared | pinggy | localhostrun | caddy | none
#   PUBLIC_HOST     Domain name when TLS_MODE=caddy (e.g. llm.internal.example.com)
#   LOG_DIR         Log & state directory (default: /tmp/local-llm-server)

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKEND="${BACKEND:-llamacpp}"
MODEL_PATH="${MODEL_PATH:-}"
MODEL_URL="${MODEL_URL:-}"
HF_REPO="${HF_REPO:-unsloth/Qwen4-35B-A3B-GGUF}"
MODEL_DIR="${MODEL_DIR:-/content/models/qwen4-35b-a3b}"
ENGRAM_OFFLOAD="${ENGRAM_OFFLOAD:-auto}"
PROXY_PORT="${PROXY_PORT:-8000}"
THINKING_MODE="${THINKING_MODE:-off}"
TLS_MODE="${TLS_MODE:-auto}"
PUBLIC_HOST="${PUBLIC_HOST:-}"
NO_AUTH="${NO_AUTH:-0}"
LOG_DIR="${LOG_DIR:-/tmp/local-llm-server}"
STATE_FILE="${LOG_DIR}/endpoint.json"

mkdir -p "${LOG_DIR}"

# Generate a secure Bearer token unless NO_AUTH=1
if [[ "${NO_AUTH}" == "1" || "${NO_AUTH}" == "true" ]]; then
  API_KEY=""
elif [[ -z "${API_KEY:-}" ]]; then
  API_KEY="sk-local-$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
fi

# Ensure pure-python oracledb driver is available for direct Oracle DB connections
python3 -c "import oracledb" >/dev/null 2>&1 || pip install -q oracledb >/dev/null 2>&1 || true

# -----------------------------------------------------------------------------
# 1. Detect NVIDIA GPU (T4 vs L4 vs other)
# -----------------------------------------------------------------------------
if ! command -v nvidia-smi >/dev/null 2>&1; then
  echo "[error] nvidia-smi not found. This script requires an NVIDIA GPU (T4, L4, etc.)." >&2
  exit 1
fi

GPU_NAME="$(nvidia-smi --query-gpu=name --format=csv,noheader | head -n 1 | xargs)"
GPU_VRAM_MB="$(nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits | head -n 1 | xargs)"
GPU_CC="$(nvidia-smi --query-gpu=compute_cap --format=csv,noheader | head -n 1 | xargs)"

GPU_TIER="t4"
if [[ "${GPU_VRAM_MB}" -ge 22000 ]]; then
  GPU_TIER="l4_or_larger"
fi

echo "[gpu] Detected: ${GPU_NAME} | VRAM: ${GPU_VRAM_MB} MiB | Compute Cap: ${GPU_CC} | Profile: ${GPU_TIER}"

# Select default model & quant per backend and GPU tier
if [[ "${BACKEND}" == "llamacpp" ]]; then
  if [[ "${GPU_TIER}" == "l4_or_larger" ]]; then
    QWEN4_QUANT="${QWEN4_QUANT:-UD-IQ4_XS}"
    LLAMA_CTX="${LLAMA_CONTEXT_LENGTH:-32768}"
  else
    QWEN4_QUANT="${QWEN4_QUANT:-UD-IQ2_XS}"
    LLAMA_CTX="${LLAMA_CONTEXT_LENGTH:-16384}"
  fi
  if [[ -n "${MODEL_PATH}" ]]; then
    _base_name="$(basename "${MODEL_PATH}")"
    _base_name="${_base_name%.gguf}"
    _base_name="${_base_name%-00001-of-*}"
    MODEL="${MODEL:-${_base_name}}"
  elif [[ -n "${MODEL_URL}" ]]; then
    _base_name="$(basename "${MODEL_URL%%\?*}")"
    _base_name="${_base_name%.gguf}"
    MODEL="${MODEL:-${_base_name}}"
  else
    MODEL="${MODEL:-Qwen4-35B-A3B-${QWEN4_QUANT}}"
  fi
  UPSTREAM_PORT=8001
elif [[ "${BACKEND}" == "ollama" ]]; then
  MODEL="${MODEL:-qwen3.5:9b}"
  UPSTREAM_PORT=11434
elif [[ "${BACKEND}" == "vllm" ]]; then
  MODEL="${MODEL:-Qwen/Qwen3.5-9B}"
  UPSTREAM_PORT=8001
else
  echo "[error] Unsupported BACKEND='${BACKEND}'. Expected 'llamacpp', 'ollama', or 'vllm'." >&2
  exit 1
fi

# -----------------------------------------------------------------------------
# 2. Stop any prior instances managed by this script
# -----------------------------------------------------------------------------
for pidfile in "${LOG_DIR}/tunnel.pid" "${LOG_DIR}/proxy.pid" "${LOG_DIR}/engine.pid"; do
  if [[ -f "${pidfile}" ]]; then
    old_pid="$(cat "${pidfile}" || true)"
    if [[ -n "${old_pid}" ]] && kill -0 "${old_pid}" 2>/dev/null; then
      kill "${old_pid}" 2>/dev/null || true
    fi
    rm -f "${pidfile}"
  fi
done

# -----------------------------------------------------------------------------
# 3. Start Inference Engine (llamacpp / Ollama / vLLM)
# -----------------------------------------------------------------------------
install_ollama_if_missing() {
  if ! command -v ollama >/dev/null 2>&1; then
    echo "[ollama] Installing Ollama (includes CUDA llama-server runtime)..."
    if ! command -v zstd >/dev/null 2>&1 && command -v apt-get >/dev/null 2>&1; then
      apt-get update -qq && apt-get install -y -qq zstd pciutils >/dev/null 2>&1 || true
    fi
    curl -fsSL https://ollama.com/install.sh | sh
  fi
}

if [[ "${BACKEND}" == "llamacpp" ]]; then
  install_ollama_if_missing

  LLAMA_BIN="${LLAMA_SERVER_BIN:-/usr/local/lib/ollama/llama-server}"
  if [[ ! -x "${LLAMA_BIN}" ]]; then
    LLAMA_BIN="$(command -v llama-server || true)"
  fi
  if [[ -z "${LLAMA_BIN}" || ! -x "${LLAMA_BIN}" ]]; then
    echo "[error] llama-server binary not found." >&2
    exit 1
  fi

  # Detect CUDA backend plugin (prefer cuda_v12 on T4 sm_75 for native kernels, else cuda_v13)
  CUDA_VER=""
  CUDA_CANDIDATES=("cuda_v12" "cuda_v13")
  if [[ "${GPU_TIER}" == "l4_or_larger" ]]; then
    CUDA_CANDIDATES=("cuda_v13" "cuda_v12")
  fi
  for ver in "${CUDA_CANDIDATES[@]}"; do
    plugin="/usr/local/lib/ollama/${ver}/libggml-cuda.so"
    [[ -f "${plugin}" ]] || continue
    test_ld="/usr/lib64-nvidia:/usr/local/lib/ollama/${ver}:/usr/local/lib/ollama:${LD_LIBRARY_PATH:-}"
    if LD_LIBRARY_PATH="${test_ld}" GGML_BACKEND_PATH="${plugin}" "${LLAMA_BIN}" --list-devices 2>&1 | grep -q "CUDA0"; then
      CUDA_VER="${ver}"
      break
    fi
  done
  if [[ -z "${CUDA_VER}" ]]; then
    echo "[error] Failed to detect CUDA0 in llama-server." >&2
    exit 1
  fi
  echo "[llamacpp] Using ${CUDA_VER} plugin (/usr/local/lib/ollama/${CUDA_VER}/libggml-cuda.so)"

  # Resolve GGUF weights file:
  #   1. Custom local path (MODEL_PATH=/path/to/file.gguf or directory containing *.gguf)
  #   2. Custom direct download URL (MODEL_URL=https://.../model.gguf)
  #   3. Default Hugging Face Qwen4-35B-A3B split repo (HF_REPO + QWEN4_QUANT)
  mkdir -p "${MODEL_DIR}"
  if ! command -v aria2c >/dev/null 2>&1 && command -v apt-get >/dev/null 2>&1; then
    apt-get update -qq && apt-get install -y -qq aria2 >/dev/null 2>&1 || true
  fi

  download_gguf() {
    local url="$1"
    local dir="$2"
    local fname="$3"
    local dest="${dir}/${fname}"
    if [[ -f "${dest}" ]] && [[ "$(stat -c%s "${dest}" 2>/dev/null || stat -f%z "${dest}")" -gt 100000000 ]]; then
      echo "[llamacpp] Cached: ${dest}"
      return 0
    fi
    echo "[llamacpp] Downloading ${fname}..."
    if command -v aria2c >/dev/null 2>&1; then
      aria2c -x 16 -s 16 -k 16M --summary-interval=5 --console-log-level=notice \
        -d "${dir}" -o "${fname}" "${url}"
    else
      curl -fL --retry 3 -o "${dest}" "${url}"
    fi
  }

  RESOLVED_GGUF=""
  if [[ -n "${MODEL_PATH}" ]]; then
    if [[ -d "${MODEL_PATH}" ]]; then
      # If user passed a directory, pick first *-00001-of-*.gguf or first *.gguf
      RESOLVED_GGUF="$(find "${MODEL_PATH}" -maxdepth 2 -name '*-00001-of-*.gguf' | sort | head -n 1 || true)"
      if [[ -z "${RESOLVED_GGUF}" ]]; then
        RESOLVED_GGUF="$(find "${MODEL_PATH}" -maxdepth 2 -name '*.gguf' ! -name '*mmproj*' | sort | head -n 1 || true)"
      fi
    else
      RESOLVED_GGUF="${MODEL_PATH}"
    fi
    if [[ -z "${RESOLVED_GGUF}" || ! -f "${RESOLVED_GGUF}" ]]; then
      echo "[error] MODEL_PATH='${MODEL_PATH}' does not exist or contains no .gguf file." >&2
      exit 1
    fi
    echo "[llamacpp] Using custom local GGUF weights: ${RESOLVED_GGUF}"
  elif [[ -n "${MODEL_URL}" ]]; then
    _url_fname="$(basename "${MODEL_URL%%\?*}")"
    download_gguf "${MODEL_URL}" "${MODEL_DIR}" "${_url_fname}"
    RESOLVED_GGUF="${MODEL_DIR}/${_url_fname}"
  else
    PART1="Qwen4-35B-A3B-${QWEN4_QUANT}-00001-of-00002.gguf"
    PART2="Qwen4-35B-A3B-${QWEN4_QUANT}-00002-of-00002.gguf"
    BASE_DL="https://huggingface.co/${HF_REPO}/resolve/main/${QWEN4_QUANT}"
    download_gguf "${BASE_DL}/${PART1}" "${MODEL_DIR}" "${PART1}"
    download_gguf "${BASE_DL}/${PART2}" "${MODEL_DIR}" "${PART2}"
    RESOLVED_GGUF="${MODEL_DIR}/${PART1}"
  fi

  pkill -f "llama-server" 2>/dev/null || true
  sleep 1

  LLAMA_ARGS=(
    -m "${RESOLVED_GGUF}"
    --alias "${MODEL}"
    --host 127.0.0.1
    --port "${UPSTREAM_PORT}"
    --no-webui
    --jinja
    -c "${LLAMA_CTX}"
    -np 1
    -ngl 99
    --fit on
    --load-mode mmap
    --lazy-mode on
    --flash-attn on
    --cache-type-k q8_0
    --cache-type-v q8_0
  )
  if [[ "${ENGRAM_OFFLOAD}" == "on" || ( "${ENGRAM_OFFLOAD}" == "auto" && "${RESOLVED_GGUF,,}" == *qwen4* ) ]]; then
    LLAMA_ARGS+=(-ot "per_layer_token_embd=CPU")
    echo "[llamacpp] Engram offload enabled (-ot per_layer_token_embd=CPU, lazy mmap)."
  fi
  if [[ "${THINKING_MODE}" == "off" ]]; then
    LLAMA_ARGS+=(--reasoning off --reasoning-budget 0)
  fi

  echo "[llamacpp] Starting llama-server (${MODEL}, path=${RESOLVED_GGUF}, ctx=${LLAMA_CTX})..."
  LD_LIBRARY_PATH="/usr/lib64-nvidia:/usr/local/lib/ollama/${CUDA_VER}:/usr/local/lib/ollama:${LD_LIBRARY_PATH:-}" \
  GGML_BACKEND_PATH="/usr/local/lib/ollama/${CUDA_VER}/libggml-cuda.so" \
  nohup "${LLAMA_BIN}" "${LLAMA_ARGS[@]}" </dev/null >"${LOG_DIR}/llama-server.log" 2>&1 &
  echo $! >"${LOG_DIR}/engine.pid"

  echo "[llamacpp] Waiting for llama-server readiness on 127.0.0.1:${UPSTREAM_PORT}..."
  for i in $(seq 1 120); do
    if curl -sf "http://127.0.0.1:${UPSTREAM_PORT}/health" | grep -q '"ok"'; then
      break
    fi
    if ! kill -0 "$(cat "${LOG_DIR}/engine.pid")" 2>/dev/null; then
      echo "[error] llama-server exited unexpectedly. Last 40 log lines:" >&2
      tail -n 40 "${LOG_DIR}/llama-server.log" >&2
      exit 1
    fi
    sleep 2
  done

  echo "[llamacpp] Warming up ${MODEL}..."
  curl -sf "http://127.0.0.1:${UPSTREAM_PORT}/v1/chat/completions" \
    -H "Content-Type: application/json" \
    -d "{\"model\":\"${MODEL}\",\"messages\":[{\"role\":\"user\",\"content\":\"OK\"}],\"max_tokens\":4,\"temperature\":0.0}" \
    >/dev/null || true

elif [[ "${BACKEND}" == "ollama" ]]; then
  install_ollama_if_missing

  if [[ "${GPU_TIER}" == "l4_or_larger" ]]; then
    OLLAMA_CTX="${OLLAMA_CONTEXT_LENGTH:-32768}"
  else
    OLLAMA_CTX="${OLLAMA_CONTEXT_LENGTH:-8192}"
  fi

  pkill -x ollama 2>/dev/null || true
  sleep 1

  echo "[ollama] Starting Ollama server (context=${OLLAMA_CTX}, kv_cache=q8_0, flash_attn=1)..."
  OLLAMA_HOST="127.0.0.1:${UPSTREAM_PORT}" \
  OLLAMA_CONTEXT_LENGTH="${OLLAMA_CTX}" \
  OLLAMA_NUM_PARALLEL=1 \
  OLLAMA_FLASH_ATTENTION=1 \
  OLLAMA_KV_CACHE_TYPE=q8_0 \
  OLLAMA_KEEP_ALIVE=-1 \
  nohup ollama serve </dev/null >"${LOG_DIR}/ollama.log" 2>&1 &
  echo $! >"${LOG_DIR}/engine.pid"

  echo "[ollama] Waiting for Ollama API on 127.0.0.1:${UPSTREAM_PORT}..."
  for i in $(seq 1 30); do
    if curl -sf "http://127.0.0.1:${UPSTREAM_PORT}/api/tags" >/dev/null 2>&1; then
      break
    fi
    sleep 1
  done

  echo "[ollama] Pulling model ${MODEL}..."
  OLLAMA_HOST="127.0.0.1:${UPSTREAM_PORT}" ollama pull "${MODEL}"

  echo "[ollama] Warming up ${MODEL} into GPU VRAM..."
  curl -sf "http://127.0.0.1:${UPSTREAM_PORT}/api/generate" \
    -H "Content-Type: application/json" \
    -d "{\"model\":\"${MODEL}\",\"prompt\":\"OK\",\"stream\":false,\"keep_alive\":-1,\"options\":{\"num_predict\":1}}" \
    >/dev/null

elif [[ "${BACKEND}" == "vllm" ]]; then
  if ! command -v vllm >/dev/null 2>&1; then
    echo "[vllm] Installing vLLM..."
    if command -v uv >/dev/null 2>&1; then
      uv pip install --system --quiet "vllm>=0.17.0" bitsandbytes
    else
      pip install -q "vllm>=0.17.0" bitsandbytes
    fi
  fi

  VLLM_ARGS=(
    serve "${MODEL}"
    --host 127.0.0.1
    --port "${UPSTREAM_PORT}"
    --api-key "${API_KEY}"
    --trust-remote-code
    --tensor-parallel-size 1
    --language-model-only
    --gpu-memory-utilization 0.90
    --enable-auto-tool-choice
    --tool-call-parser qwen3_coder
    --reasoning-parser qwen3
  )

  if [[ "${THINKING_MODE}" == "off" ]]; then
    VLLM_ARGS+=(--default-chat-template-kwargs '{"enable_thinking": false}')
  fi

  if [[ "${GPU_TIER}" == "l4_or_larger" ]]; then
    echo "[vllm] Configuring for L4/24GB+ GPU (FP8 + BF16, max-model-len=32768)..."
    VLLM_ARGS+=(--dtype bfloat16 --quantization fp8 --max-model-len 32768)
  else
    echo "[vllm] Configuring for T4/16GB GPU (FP16 + 4-bit bitsandbytes, max-model-len=16384)..."
    VLLM_ARGS+=(--dtype half --quantization bitsandbytes --load-format bitsandbytes --max-model-len 16384 --enforce-eager)
  fi

  echo "[vllm] Starting vLLM server..."
  nohup vllm "${VLLM_ARGS[@]}" >"${LOG_DIR}/vllm.log" 2>&1 &
  echo $! >"${LOG_DIR}/engine.pid"

  echo "[vllm] Waiting for vLLM readiness on 127.0.0.1:${UPSTREAM_PORT} (may take 1-3 min on first download)..."
  for i in $(seq 1 180); do
    if curl -sf -H "Authorization: Bearer ${API_KEY}" "http://127.0.0.1:${UPSTREAM_PORT}/v1/models" >/dev/null 2>&1; then
      break
    fi
    if ! kill -0 "$(cat "${LOG_DIR}/engine.pid")" 2>/dev/null; then
      echo "[error] vLLM exited unexpectedly. Last 40 log lines:" >&2
      tail -n 40 "${LOG_DIR}/vllm.log" >&2
      exit 1
    fi
    sleep 2
  done
fi

# -----------------------------------------------------------------------------
# 4. Start OpenAI-Compatible Proxy + Interactive Report UI (Port 8000)
# -----------------------------------------------------------------------------
echo "[proxy] Starting OpenAI-compatible proxy on 127.0.0.1:${PROXY_PORT}..."
UPSTREAM_URL="http://127.0.0.1:${UPSTREAM_PORT}" \
UPSTREAM_BACKEND="${BACKEND}" \
API_KEY="${API_KEY}" \
PROXY_HOST="127.0.0.1" \
PROXY_PORT="${PROXY_PORT}" \
DEFAULT_MODEL="${MODEL}" \
THINKING_MODE="${THINKING_MODE}" \
nohup python3 "${SCRIPT_DIR}/openai_auth_proxy.py" >"${LOG_DIR}/proxy.log" 2>&1 &
echo $! >"${LOG_DIR}/proxy.pid"

for i in $(seq 1 15); do
  if curl -sf "http://127.0.0.1:${PROXY_PORT}/health" >/dev/null 2>&1; then
    break
  fi
  sleep 1
done

# -----------------------------------------------------------------------------
# 5. Expose over HTTPS (Required by Oracle Autonomous Database & Public UI)
# -----------------------------------------------------------------------------
HTTPS_URL=""
AI_ENDPOINT_HOST=""

wait_https_health() {
  local url="$1"
  local attempts="${2:-12}"
  for _ in $(seq 1 "${attempts}"); do
    if curl -sf --max-time 5 "${url}/health" >/dev/null 2>&1; then
      return 0
    fi
    sleep 2
  done
  return 1
}

start_cloudflared_quick() {
  local cf_bin="${LOG_DIR}/cloudflared"
  if command -v cloudflared >/dev/null 2>&1; then
    cf_bin="$(command -v cloudflared)"
  elif [[ ! -x "${cf_bin}" ]]; then
    echo "[tls] Downloading cloudflared..."
    curl -fsSL "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64" \
      -o "${cf_bin}"
    chmod +x "${cf_bin}"
  fi

  echo "[tls] Starting Cloudflare Quick Tunnel (HTTPS -> http://127.0.0.1:${PROXY_PORT})..."
  rm -f "${LOG_DIR}/cloudflared.log"
  nohup "${cf_bin}" tunnel --no-autoupdate --url "http://127.0.0.1:${PROXY_PORT}" \
    </dev/null >"${LOG_DIR}/cloudflared.log" 2>&1 &
  echo $! >"${LOG_DIR}/tunnel.pid"

  for _ in $(seq 1 20); do
    HTTPS_URL="$(grep -oE 'https://[a-z0-9-]+\.trycloudflare\.com' "${LOG_DIR}/cloudflared.log" 2>/dev/null | head -n 1 || true)"
    if [[ -n "${HTTPS_URL}" ]]; then
      if wait_https_health "${HTTPS_URL}" 8; then
        return 0
      fi
      echo "[tls] Cloudflare Quick Tunnel DNS not reachable yet (${HTTPS_URL})."
      break
    fi
    if grep -q "status 429" "${LOG_DIR}/cloudflared.log" 2>/dev/null; then
      echo "[tls] Cloudflare Quick Tunnel returned HTTP 429 (shared IP rate limit)."
      break
    fi
    sleep 1
  done

  kill "$(cat "${LOG_DIR}/tunnel.pid")" 2>/dev/null || true
  HTTPS_URL=""
  return 1
}

start_pinggy() {
  echo "[tls] Starting Pinggy SSH HTTPS tunnel (HTTPS -> http://127.0.0.1:${PROXY_PORT})..."
  rm -f "${LOG_DIR}/pinggy.log"
  nohup ssh -p 443 \
            -o StrictHostKeyChecking=no \
            -o UserKnownHostsFile=/dev/null \
            -o ServerAliveInterval=20 \
            -o ServerAliveCountMax=3 \
            -o ExitOnForwardFailure=yes \
            -R "0:127.0.0.1:${PROXY_PORT}" \
            a.pinggy.io \
    </dev/null >"${LOG_DIR}/pinggy.log" 2>&1 &
  echo $! >"${LOG_DIR}/tunnel.pid"

  for _ in $(seq 1 20); do
    HTTPS_URL="$(grep -oE 'https://[a-zA-Z0-9.-]+\.(run\.pinggy-free\.link|a\.free\.pinggy\.link|free\.pinggy\.net)' "${LOG_DIR}/pinggy.log" 2>/dev/null | head -n 1 || true)"
    if [[ -n "${HTTPS_URL}" ]]; then
      if wait_https_health "${HTTPS_URL}" 10; then
        return 0
      fi
      break
    fi
    sleep 1
  done

  kill "$(cat "${LOG_DIR}/tunnel.pid")" 2>/dev/null || true
  HTTPS_URL=""
  return 1
}

start_localhostrun() {
  echo "[tls] Starting localhost.run SSH HTTPS tunnel (HTTPS -> http://127.0.0.1:${PROXY_PORT})..."
  rm -f "${LOG_DIR}/localhostrun.log"
  nohup ssh -o StrictHostKeyChecking=no \
            -o UserKnownHostsFile=/dev/null \
            -o ServerAliveInterval=30 \
            -o ExitOnForwardFailure=yes \
            -R "80:127.0.0.1:${PROXY_PORT}" \
            nokey@localhost.run \
    </dev/null >"${LOG_DIR}/localhostrun.log" 2>&1 &
  echo $! >"${LOG_DIR}/tunnel.pid"

  for _ in $(seq 1 25); do
    HTTPS_URL="$(grep -oE 'https://[a-z0-9.-]+\.lhr\.life' "${LOG_DIR}/localhostrun.log" 2>/dev/null | head -n 1 || true)"
    if [[ -n "${HTTPS_URL}" ]]; then
      if wait_https_health "${HTTPS_URL}" 10; then
        return 0
      fi
      break
    fi
    sleep 1
  done

  kill "$(cat "${LOG_DIR}/tunnel.pid")" 2>/dev/null || true
  HTTPS_URL=""
  return 1
}

if [[ "${TLS_MODE}" == "auto" ]]; then
  if ! start_cloudflared_quick; then
    echo "[tls] Falling back to Pinggy HTTPS tunnel..."
    if ! start_pinggy; then
      echo "[tls] Falling back to localhost.run HTTPS tunnel..."
      start_localhostrun || {
        echo "[error] All HTTPS tunnels (cloudflared, pinggy, localhost.run) failed." >&2
        exit 1
      }
    fi
  fi
  AI_ENDPOINT_HOST="${HTTPS_URL#https://}"

elif [[ "${TLS_MODE}" == "cloudflared" ]]; then
  start_cloudflared_quick || {
    echo "[error] Failed to acquire Cloudflare tunnel URL." >&2
    cat "${LOG_DIR}/cloudflared.log" >&2
    exit 1
  }
  AI_ENDPOINT_HOST="${HTTPS_URL#https://}"

elif [[ "${TLS_MODE}" == "pinggy" ]]; then
  start_pinggy || {
    echo "[error] Failed to acquire Pinggy tunnel URL." >&2
    cat "${LOG_DIR}/pinggy.log" >&2
    exit 1
  }
  AI_ENDPOINT_HOST="${HTTPS_URL#https://}"

elif [[ "${TLS_MODE}" == "localhostrun" ]]; then
  start_localhostrun || {
    echo "[error] Failed to acquire localhost.run tunnel URL." >&2
    cat "${LOG_DIR}/localhostrun.log" >&2
    exit 1
  }
  AI_ENDPOINT_HOST="${HTTPS_URL#https://}"

elif [[ "${TLS_MODE}" == "caddy" ]]; then
  if [[ -z "${PUBLIC_HOST}" ]]; then
    echo "[error] TLS_MODE=caddy requires PUBLIC_HOST=your.domain.example.com" >&2
    exit 1
  fi
  cat >"${LOG_DIR}/Caddyfile" <<EOF
${PUBLIC_HOST} {
    reverse_proxy 127.0.0.1:${PROXY_PORT}
}
EOF
  HTTPS_URL="https://${PUBLIC_HOST}"
  AI_ENDPOINT_HOST="${PUBLIC_HOST}"
  echo "[tls] Wrote ${LOG_DIR}/Caddyfile. Start Caddy with: caddy run --config ${LOG_DIR}/Caddyfile"

else
  HTTPS_URL="http://127.0.0.1:${PROXY_PORT}"
  AI_ENDPOINT_HOST="127.0.0.1:${PROXY_PORT}"
fi

# Save machine-readable connection info (restrict permissions since it may contain API_KEY)
umask 077
python3 - <<PY
import json
info = {
    "gpu_name": "${GPU_NAME}",
    "gpu_vram_mb": int("${GPU_VRAM_MB}"),
    "gpu_tier": "${GPU_TIER}",
    "backend": "${BACKEND}",
    "model": "${MODEL}",
    "model_path": "${RESOLVED_GGUF:-}",
    "thinking_mode": "${THINKING_MODE}",
    "tls_mode": "${TLS_MODE}",
    "auth_enabled": bool("${API_KEY}"),
    "base_url": "${HTTPS_URL}",
    "ai_endpoint_host": "${AI_ENDPOINT_HOST}",
    "api_key": "${API_KEY}",
    "local_proxy_url": "http://127.0.0.1:${PROXY_PORT}",
}
with open("${STATE_FILE}", "w") as f:
    json.dump(info, f, indent=2)
PY

echo ""
echo "========================================================================"
echo " ${MODEL} Server Ready for Interactive Report UI & Oracle Select AI"
echo "========================================================================"
echo " GPU:           ${GPU_NAME} (${GPU_VRAM_MB} MiB)"
echo " Backend:       ${BACKEND} | Model: ${MODEL} | Thinking: ${THINKING_MODE}"
echo " HTTPS Base:    ${HTTPS_URL}"
echo " Endpoint Host: ${AI_ENDPOINT_HOST}"
echo " Auth:          $([[ -n "${API_KEY}" ]] && echo "Bearer API Key (${API_KEY})" || echo "Disabled (open UI)")"
echo " State File:    ${STATE_FILE}"
echo "------------------------------------------------------------------------"
echo " Paste into select-ai/sql/config.sql:"
echo "   define AI_PROVIDER='local'"
echo "   define AI_ENDPOINT='${AI_ENDPOINT_HOST}'"
echo "   define AI_KEY='${API_KEY}'"
echo "   define AI_MODEL='${MODEL}'"
echo "   define AI_EMBEDDING_MODEL='database:ALL_MINILM_L12_V2'"
echo "   define AI_PRIVATE_TARGET='false'"
echo "========================================================================"
