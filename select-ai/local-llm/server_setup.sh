#!/usr/bin/env bash
# End-to-end Qwen3.5-9B local LLM server bootstrap for Oracle Autonomous Database Select AI.
# Supports NVIDIA T4 (16 GB) and NVIDIA L4 (24 GB) GPUs (as well as A100/H100).
#
# Environment variables (all optional):
#   BACKEND         ollama (default, best for both T4 & L4) | vllm (FP8 on L4, 4-bit bnb on T4)
#   MODEL           Ollama: qwen3.5:9b (default) | vLLM: Qwen/Qwen3.5-9B (default)
#   API_KEY         Bearer token required by Oracle DBMS_CLOUD_AI (auto-generated if empty)
#   PROXY_PORT      Local OpenAI-compatible proxy port (default: 8000)
#   THINKING_MODE   off (default, recommended for Select AI NL2SQL) | on
#   TLS_MODE        cloudflared (default, instant HTTPS for Colab/dev) | caddy | none
#   PUBLIC_HOST     Domain name when TLS_MODE=caddy (e.g. llm.internal.example.com)
#   LOG_DIR         Log & state directory (default: /tmp/qwen35-server)

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKEND="${BACKEND:-ollama}"
PROXY_PORT="${PROXY_PORT:-8000}"
THINKING_MODE="${THINKING_MODE:-off}"
TLS_MODE="${TLS_MODE:-auto}"
PUBLIC_HOST="${PUBLIC_HOST:-}"
LOG_DIR="${LOG_DIR:-/tmp/qwen35-server}"
STATE_FILE="${LOG_DIR}/endpoint.json"

mkdir -p "${LOG_DIR}"

# Generate a secure Bearer token if not provided
if [[ -z "${API_KEY:-}" ]]; then
  API_KEY="sk-local-$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
fi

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

# Select default model per backend
if [[ "${BACKEND}" == "ollama" ]]; then
  MODEL="${MODEL:-qwen3.5:9b}"
  UPSTREAM_PORT=11434
elif [[ "${BACKEND}" == "vllm" ]]; then
  MODEL="${MODEL:-Qwen/Qwen3.5-9B}"
  UPSTREAM_PORT=8001
else
  echo "[error] Unsupported BACKEND='${BACKEND}'. Expected 'ollama' or 'vllm'." >&2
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
# 3. Start Inference Engine (Ollama or vLLM) tuned for T4 (16GB) vs L4 (24GB)
# -----------------------------------------------------------------------------
if [[ "${BACKEND}" == "ollama" ]]; then
  if ! command -v ollama >/dev/null 2>&1; then
    echo "[ollama] Installing Ollama..."
    # Ensure zstd is available for newer Ollama tarballs
    if ! command -v zstd >/dev/null 2>&1 && command -v apt-get >/dev/null 2>&1; then
      apt-get update -qq && apt-get install -y -qq zstd pciutils >/dev/null 2>&1 || true
    fi
    curl -fsSL https://ollama.com/install.sh | sh
  fi

  # Tune KV cache & context window per GPU VRAM / host RAM tier:
  # - T4 (16 GB VRAM, often 12.7 GB host RAM on Colab): 8192 context + 1 parallel slot avoids host OOM on cold load
  # - L4 (24 GB VRAM, 53 GB host RAM): 32768 context comfortably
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

  echo "[ollama] Pulling model ${MODEL} (~6.6 GB for qwen3.5:9b)..."
  OLLAMA_HOST="127.0.0.1:${UPSTREAM_PORT}" ollama pull "${MODEL}"

  echo "[ollama] Warming up ${MODEL} into GPU VRAM..."
  curl -sf "http://127.0.0.1:${UPSTREAM_PORT}/api/generate" \
    -H "Content-Type: application/json" \
    -d "{\"model\":\"${MODEL}\",\"prompt\":\"OK\",\"stream\":false,\"keep_alive\":-1,\"options\":{\"num_predict\":1}}" \
    >/dev/null

elif [[ "${BACKEND}" == "vllm" ]]; then
  if ! command -v vllm >/dev/null 2>&1; then
    echo "[vllm] Installing vLLM (>=0.17.0 for Qwen3.5-9B)..."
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
    # L4 (24 GB, sm_89): native BF16 + FP8 (~11 GB weights, ample 32K KV cache)
    echo "[vllm] Configuring for L4/24GB+ GPU (FP8 + BF16, max-model-len=32768)..."
    VLLM_ARGS+=(--dtype bfloat16 --quantization fp8 --max-model-len 32768)
  else
    # T4 (16 GB, sm_75): no BF16/FP8 hardware -> float16 + 4-bit bitsandbytes (~6.5 GB)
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
# 4. Start Authenticated OpenAI-Compatible Proxy (Port 8000)
# -----------------------------------------------------------------------------
echo "[proxy] Starting OpenAI-compatible Bearer-auth proxy on 127.0.0.1:${PROXY_PORT}..."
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
# 5. Expose over HTTPS (Required by Oracle Autonomous Database DBMS_CLOUD_AI)
# -----------------------------------------------------------------------------
HTTPS_URL=""
AI_ENDPOINT_HOST=""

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
      return 0
    fi
    if grep -q "status 429" "${LOG_DIR}/cloudflared.log" 2>/dev/null; then
      echo "[tls] Cloudflare Quick Tunnel returned HTTP 429 (shared IP rate limit)."
      kill "$(cat "${LOG_DIR}/tunnel.pid")" 2>/dev/null || true
      return 1
    fi
    sleep 1
  done

  kill "$(cat "${LOG_DIR}/tunnel.pid")" 2>/dev/null || true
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
      return 0
    fi
    sleep 1
  done

  kill "$(cat "${LOG_DIR}/tunnel.pid")" 2>/dev/null || true
  return 1
}

if [[ "${TLS_MODE}" == "auto" || "${TLS_MODE}" == "cloudflared" ]]; then
  if ! start_cloudflared_quick; then
    if [[ "${TLS_MODE}" == "auto" ]]; then
      echo "[tls] Falling back to localhost.run HTTPS tunnel..."
      start_localhostrun || {
        echo "[error] Both Cloudflare Quick Tunnel and localhost.run failed." >&2
        exit 1
      }
    else
      echo "[error] Failed to acquire Cloudflare tunnel URL. Log:" >&2
      cat "${LOG_DIR}/cloudflared.log" >&2
      exit 1
    fi
  fi

  AI_ENDPOINT_HOST="${HTTPS_URL#https://}"
  echo "[tls] Waiting for HTTPS endpoint ${HTTPS_URL}/health ..."
  for _ in $(seq 1 20); do
    if curl -sf "${HTTPS_URL}/health" >/dev/null 2>&1; then
      break
    fi
    sleep 2
  done

elif [[ "${TLS_MODE}" == "localhostrun" ]]; then
  start_localhostrun || {
    echo "[error] Failed to acquire localhost.run tunnel URL." >&2
    cat "${LOG_DIR}/localhostrun.log" >&2
    exit 1
  }
  AI_ENDPOINT_HOST="${HTTPS_URL#https://}"
  echo "[tls] Waiting for HTTPS endpoint ${HTTPS_URL}/health ..."
  for _ in $(seq 1 20); do
    if curl -sf "${HTTPS_URL}/health" >/dev/null 2>&1; then
      break
    fi
    sleep 2
  done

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

# Save machine-readable connection info (restrict permissions since it contains API_KEY)
umask 077
python3 - <<PY
import json
info = {
    "gpu_name": "${GPU_NAME}",
    "gpu_vram_mb": int("${GPU_VRAM_MB}"),
    "gpu_tier": "${GPU_TIER}",
    "backend": "${BACKEND}",
    "model": "${MODEL}",
    "thinking_mode": "${THINKING_MODE}",
    "tls_mode": "${TLS_MODE}",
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
echo " Qwen3.5-9B Server Ready for Oracle Autonomous Database Select AI"
echo "========================================================================"
echo " GPU:           ${GPU_NAME} (${GPU_VRAM_MB} MiB)"
echo " Backend:       ${BACKEND} | Model: ${MODEL} | Thinking: ${THINKING_MODE}"
echo " HTTPS Base:    ${HTTPS_URL}"
echo " Endpoint Host: ${AI_ENDPOINT_HOST}"
echo " API Key:       ${API_KEY}"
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
