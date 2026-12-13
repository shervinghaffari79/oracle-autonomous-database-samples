#!/usr/bin/env bash
# End-to-end Google Colab GPU deployment for Qwen3.5-9B using official google-colab-cli.
#
# Usage:
#   ./deploy_colab.sh [--gpu T4|L4] [--backend ollama|vllm] [--session NAME] [--auth adc|oauth2] [--thinking off|on]
#
# Examples:
#   ./deploy_colab.sh --gpu T4                       # 16 GB T4 + Ollama qwen3.5:9b + HTTPS tunnel
#   ./deploy_colab.sh --gpu L4 --backend vllm        # 24 GB L4 + vLLM FP8 Qwen/Qwen3.5-9B + HTTPS tunnel
#   ./deploy_colab.sh --gpu L4 --session qwen35-l4   # Named L4 session

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
COLAB_BIN="${COLAB_BIN:-$(command -v colab || echo "${HOME}/.local/bin/colab")}"

GPU="T4"
BACKEND="ollama"
SESSION="qwen35-local-llm"
AUTH_MODE="adc"
THINKING_MODE="off"
TLS_MODE="${TLS_MODE:-auto}"
API_KEY="${API_KEY:-}"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --gpu)       GPU="$2"; shift 2 ;;
    --backend)   BACKEND="$2"; shift 2 ;;
    --session|-s) SESSION="$2"; shift 2 ;;
    --auth)      AUTH_MODE="$2"; shift 2 ;;
    --thinking)  THINKING_MODE="$2"; shift 2 ;;
    --tls)       TLS_MODE="$2"; shift 2 ;;
    --api-key)   API_KEY="$2"; shift 2 ;;
    -h|--help)
      sed -n '2,12p' "$0"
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

if [[ -z "${API_KEY}" ]]; then
  API_KEY="sk-local-$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
fi

echo "[deploy] Ensuring Colab session '${SESSION}' is ready (GPU=${GPU}, backend=${BACKEND}, auth=${AUTH_MODE})..."
if "${COLAB_BIN}" --auth "${AUTH_MODE}" status -s "${SESSION}" >/dev/null 2>&1; then
  echo "[deploy] Reusing existing active session '${SESSION}'."
else
  "${COLAB_BIN}" --auth "${AUTH_MODE}" new -s "${SESSION}" --gpu "${GPU}"
fi

echo "[deploy] Creating /content/local-llm on Colab VM..."
printf 'import os; os.makedirs("/content/local-llm/support-site", exist_ok=True)\n' \
  | "${COLAB_BIN}" --auth "${AUTH_MODE}" exec -s "${SESSION}" --timeout 120

echo "[deploy] Uploading server, Ask Oracle APEX UI, and sample data..."
"${COLAB_BIN}" --auth "${AUTH_MODE}" upload -s "${SESSION}" \
  "${SCRIPT_DIR}/openai_auth_proxy.py" "/content/local-llm/openai_auth_proxy.py"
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
"${COLAB_BIN}" --auth "${AUTH_MODE}" exec -s "${SESSION}" --timeout 600 <<PY
import os, subprocess, sys
env = os.environ.copy()
env["BACKEND"] = ${BACKEND@Q}
env["API_KEY"] = ${API_KEY@Q}
env["THINKING_MODE"] = ${THINKING_MODE@Q}
env["TLS_MODE"] = ${TLS_MODE@Q}
subprocess.run(["chmod", "+x", "/content/local-llm/server_setup.sh"], check=True)
proc = subprocess.Popen(
    ["bash", "/content/local-llm/server_setup.sh"],
    env=env,
    stdout=subprocess.PIPE,
    stderr=subprocess.STDOUT,
    text=True,
    bufsize=1,
)
for line in proc.stdout:
    print(line, end="", flush=True)
rc = proc.wait()
if rc != 0:
    raise SystemExit(rc)
PY

LOCAL_STATE="/tmp/${SESSION}_endpoint.json"
rm -f "${LOCAL_STATE}"
"${COLAB_BIN}" --auth "${AUTH_MODE}" download -s "${SESSION}" \
  "/tmp/qwen35-server/endpoint.json" "${LOCAL_STATE}"
chmod 600 "${LOCAL_STATE}"

BASE_URL="$(python3 -c "import json; print(json.load(open('${LOCAL_STATE}'))['base_url'])")"
MODEL="$(python3 -c "import json; print(json.load(open('${LOCAL_STATE}'))['model'])")"

echo ""
echo "[deploy] Running remote end-to-end verification against ${BASE_URL}..."
python3 "${SCRIPT_DIR}/verify_endpoint.py" \
  --base-url "${BASE_URL}" \
  --api-key "${API_KEY}" \
  --model "${MODEL}"

echo ""
echo "[deploy] Saved endpoint metadata locally to: ${LOCAL_STATE}"
echo "[deploy] To stop the Colab GPU when finished:"
echo "  ${COLAB_BIN} --auth ${AUTH_MODE} stop -s ${SESSION}"
