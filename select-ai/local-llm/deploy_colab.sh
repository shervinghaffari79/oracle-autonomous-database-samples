#!/usr/bin/env bash
# End-to-end Google Colab GPU deployment using official google-colab-cli.
# Defaults to Qwen4-35B-A3B (~57B total params w/ 20.5B Engram lazy-mmap offload) via llama-server.
#
# Usage:
#   ./deploy_colab.sh [--gpu T4|L4] [--backend llamacpp|ollama|vllm] [--quant UD-IQ2_XXS|UD-IQ2_XS|UD-IQ2_S|UD-IQ4_XS]
#                     [--model-path /path/on/colab/model.gguf] [--model-dir /dir] [--model-url https://.../file.gguf]
#                     [--hf-repo ORG/REPO] [--model ALIAS] [--session NAME] [--auth oauth2|adc] [--thinking off|on]
#                     [--tls auto|pinggy|cloudflared|localhostrun] [--no-auth]
#
# Examples:
#   ./deploy_colab.sh --gpu T4 --no-auth                                   # T4 + Qwen4-35B-A3B (UD-IQ2_XS, ~12.3 GB VRAM)
#   ./deploy_colab.sh --gpu T4 --quant UD-IQ2_XXS --no-auth                # T4 + Qwen4-35B-A3B (UD-IQ2_XXS, ~11.1 GB VRAM)
#   ./deploy_colab.sh --gpu T4 --model-path /content/drive/MyDrive/models/my-qwen4.gguf --no-auth
#   ./deploy_colab.sh --gpu L4 --no-auth                                   # L4 + Qwen4-35B-A3B (UD-IQ4_XS, ~20.5 GB VRAM)
#   ./deploy_colab.sh --gpu L4 --backend ollama --model hf.co/Apexintelligence-AI/Apex-35B-V1.0-GGUF:IQ4_XS --no-auth

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
COLAB_BIN="${COLAB_BIN:-$(command -v colab || echo "${HOME}/.local/bin/colab")}"

GPU="T4"
BACKEND="llamacpp"
QWEN4_QUANT=""
MODEL=""
MODEL_PATH=""
MODEL_DIR=""
MODEL_URL=""
HF_REPO=""
SESSION="qwen4-local-llm"
AUTH_MODE="oauth2"
THINKING_MODE="off"
TLS_MODE="${TLS_MODE:-auto}"
API_KEY="${API_KEY:-}"
NO_AUTH="0"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --gpu)        GPU="$2"; shift 2 ;;
    --backend)    BACKEND="$2"; shift 2 ;;
    --quant)      QWEN4_QUANT="$2"; shift 2 ;;
    --model)      MODEL="$2"; shift 2 ;;
    --model-path) MODEL_PATH="$2"; shift 2 ;;
    --model-dir)  MODEL_DIR="$2"; shift 2 ;;
    --model-url)  MODEL_URL="$2"; shift 2 ;;
    --hf-repo)    HF_REPO="$2"; shift 2 ;;
    --session|-s) SESSION="$2"; shift 2 ;;
    --auth)       AUTH_MODE="$2"; shift 2 ;;
    --thinking)   THINKING_MODE="$2"; shift 2 ;;
    --tls)        TLS_MODE="$2"; shift 2 ;;
    --api-key)    API_KEY="$2"; shift 2 ;;
    --no-auth)    NO_AUTH="1"; shift ;;
    -h|--help)
      sed -n '2,16p' "$0"
      exit 0
      ;;
    *)
      echo "[error] Unknown option: $1" >&2
      exit 1
      ;;
  esac
done

if [[ ! -x "${COLAB_BIN}" ]]; then
  echo "[error] colab CLI not found at '${COLAB_BIN}'. Install with: uv tool install google-colab-cli" >&2
  exit 1
fi

if [[ "${NO_AUTH}" == "1" ]]; then
  API_KEY=""
elif [[ -z "${API_KEY}" ]]; then
  API_KEY="sk-local-$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
fi

echo "[deploy] Ensuring Colab session '${SESSION}' is ready (GPU=${GPU}, backend=${BACKEND}, auth=${AUTH_MODE})..."
if "${COLAB_BIN}" --auth "${AUTH_MODE}" status 2>/dev/null | grep -Fq "${SESSION}"; then
  echo "[deploy] Reusing existing active session '${SESSION}'."
else
  "${COLAB_BIN}" --auth "${AUTH_MODE}" new -s "${SESSION}" --gpu "${GPU}"
fi

echo "[deploy] Creating /content/local-llm on Colab VM..."
printf 'import os; os.makedirs("/content/local-llm/support-site", exist_ok=True)\n' \
  | "${COLAB_BIN}" --auth "${AUTH_MODE}" exec -s "${SESSION}" --timeout 120

echo "[deploy] Uploading server, Interactive Report UI, and sample data..."
"${COLAB_BIN}" --auth "${AUTH_MODE}" upload -s "${SESSION}" \
  "${SCRIPT_DIR}/report_context.py" "/content/local-llm/report_context.py"
"${COLAB_BIN}" --auth "${AUTH_MODE}" upload -s "${SESSION}" \
  "${SCRIPT_DIR}/openai_auth_proxy.py" "/content/local-llm/openai_auth_proxy.py"
"${COLAB_BIN}" --auth "${AUTH_MODE}" upload -s "${SESSION}" \
  "${SCRIPT_DIR}/data_importers.py" "/content/local-llm/data_importers.py"
"${COLAB_BIN}" --auth "${AUTH_MODE}" upload -s "${SESSION}" \
  "${SCRIPT_DIR}/apex_backend.py" "/content/local-llm/apex_backend.py"
"${COLAB_BIN}" --auth "${AUTH_MODE}" upload -s "${SESSION}" \
  "${SCRIPT_DIR}/apex_ui.html" "/content/local-llm/apex_ui.html"
"${COLAB_BIN}" --auth "${AUTH_MODE}" upload -s "${SESSION}" \
  "${SCRIPT_DIR}/server_setup.sh" "/content/local-llm/server_setup.sh"
"${COLAB_BIN}" --auth "${AUTH_MODE}" upload -s "${SESSION}" \
  "${SCRIPT_DIR}/verify_endpoint.py" "/content/local-llm/verify_endpoint.py"
if [[ -f "${SCRIPT_DIR}/../sql/data/movie_from_book/movie_from_book.csv" ]]; then
  "${COLAB_BIN}" --auth "${AUTH_MODE}" upload -s "${SESSION}" \
    "${SCRIPT_DIR}/../sql/data/movie_from_book/movie_from_book.csv" "/content/local-llm/movie_from_book.csv"
fi
for html_doc in "${SCRIPT_DIR}"/../sql/support-site/*.html; do
  [[ -f "${html_doc}" ]] || continue
  "${COLAB_BIN}" --auth "${AUTH_MODE}" upload -s "${SESSION}" \
    "${html_doc}" "/content/local-llm/support-site/$(basename "${html_doc}")"
done

echo "[deploy] Running server_setup.sh on Colab ${GPU} runtime (streaming output)..."
ENV_B64="$(
  BACKEND="${BACKEND}" API_KEY="${API_KEY}" NO_AUTH="${NO_AUTH}" \
  THINKING_MODE="${THINKING_MODE}" TLS_MODE="${TLS_MODE}" \
  QWEN4_QUANT="${QWEN4_QUANT}" MODEL="${MODEL}" MODEL_PATH="${MODEL_PATH}" \
  MODEL_DIR="${MODEL_DIR}" MODEL_URL="${MODEL_URL}" HF_REPO="${HF_REPO}" \
  python3 -c 'import base64, json, os; keys=("BACKEND","API_KEY","NO_AUTH","THINKING_MODE","TLS_MODE","QWEN4_QUANT","MODEL","MODEL_PATH","MODEL_DIR","MODEL_URL","HF_REPO"); d={k: os.environ.get(k, "") for k in keys if os.environ.get(k, "") != "" or k in ("BACKEND","API_KEY","NO_AUTH","THINKING_MODE","TLS_MODE")}; print(base64.b64encode(json.dumps(d).encode()).decode())'
)"
"${COLAB_BIN}" --auth "${AUTH_MODE}" exec -s "${SESSION}" --timeout 900 <<PY
import base64, json, os, select, subprocess
env = os.environ.copy()
env.update(json.loads(base64.b64decode("${ENV_B64}").decode()))
subprocess.run(["chmod", "+x", "/content/local-llm/server_setup.sh"], check=True)
proc = subprocess.Popen(
    ["bash", "/content/local-llm/server_setup.sh"],
    env=env,
    stdout=subprocess.PIPE,
    stderr=subprocess.STDOUT,
    text=True,
    bufsize=1,
)
while True:
    ready, _, _ = select.select([proc.stdout], [], [], 12.0)
    if ready:
        line = proc.stdout.readline()
        if not line:
            break
        print(line, end="", flush=True)
    else:
        if proc.poll() is not None:
            break
        print("[deploy] ...still working...", flush=True)
rc = proc.wait()
if rc != 0:
    raise SystemExit(rc)
PY

LOCAL_STATE="/tmp/${SESSION}_endpoint.json"
rm -f "${LOCAL_STATE}"
"${COLAB_BIN}" --auth "${AUTH_MODE}" download -s "${SESSION}" \
  "/tmp/local-llm-server/endpoint.json" "${LOCAL_STATE}"
chmod 600 "${LOCAL_STATE}"

BASE_URL="$(python3 -c "import json; print(json.load(open('${LOCAL_STATE}'))['base_url'])")"
RESOLVED_MODEL="$(python3 -c "import json; print(json.load(open('${LOCAL_STATE}'))['model'])")"

echo ""
echo "[deploy] Running remote end-to-end verification against ${BASE_URL}..."
python3 "${SCRIPT_DIR}/verify_endpoint.py" \
  --base-url "${BASE_URL}" \
  --api-key "${API_KEY}" \
  --model "${RESOLVED_MODEL}"

echo ""
echo "[deploy] Saved endpoint metadata locally to: ${LOCAL_STATE}"
echo "[deploy] To stop the Colab GPU when finished:"
echo "  ${COLAB_BIN} --auth ${AUTH_MODE} stop -s ${SESSION}"
