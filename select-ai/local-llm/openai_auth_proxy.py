#!/usr/bin/env python3
"""
Authenticated OpenAI-compatible reverse proxy for Oracle Autonomous Database Select AI.

Why this proxy exists:
1. Oracle DBMS_CLOUD_AI sends `Authorization: Bearer <API_KEY>` when calling
   OpenAI-compatible `provider_endpoint` servers. Ollama has no built-in Bearer auth.
2. Qwen3.5-9B enables chain-of-thought thinking by default. For Oracle Select AI
   NL2SQL (`SELECT AI showsql/runsql`), thinking tokens slow down SQL generation
   and can cause truncation or stray `<think>` tags. This proxy sets `think: false`
   (Ollama) / `chat_template_kwargs.enable_thinking: false` (vLLM) when
   THINKING_MODE=off (default) and strips any stray `<think>...</think>` blocks
   from non-streaming assistant content.

Zero third-party dependencies (Python 3 stdlib only).
"""

import base64
import hmac
import http.server
import json
import os
import re
import socketserver
import sys
import urllib.error
import urllib.parse
import urllib.request

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

UPSTREAM_URL = os.environ.get("UPSTREAM_URL", "http://127.0.0.1:11434").rstrip("/")
UPSTREAM_BACKEND = os.environ.get("UPSTREAM_BACKEND", "ollama").lower()
_UPSTREAM_HOST = (urllib.parse.urlparse(UPSTREAM_URL).hostname or "").lower()
_UPSTREAM_OPENER = (
    urllib.request.build_opener(urllib.request.ProxyHandler({}))
    if _UPSTREAM_HOST in ("127.0.0.1", "localhost", "::1")
    else urllib.request.build_opener()
)
API_KEY = os.environ.get("API_KEY", "")
PROXY_HOST = os.environ.get("PROXY_HOST", "127.0.0.1")
PROXY_PORT = int(os.environ.get("PROXY_PORT", "8000"))
DEFAULT_MODEL = os.environ.get("DEFAULT_MODEL", "qwen3.5:9b")
THINKING_MODE = os.environ.get("THINKING_MODE", "off").lower()
REQUEST_TIMEOUT = int(os.environ.get("REQUEST_TIMEOUT", "300"))
APEX_UI_HTML = os.path.join(SCRIPT_DIR, "apex_ui.html")

THINK_BLOCK_RE = re.compile(r"<think>.*?</think>\s*", flags=re.DOTALL)

_APEX_BACKEND = None


def _get_apex_backend():
    global _APEX_BACKEND
    if _APEX_BACKEND is None:
        from apex_backend import ApexSelectAIBackend

        _APEX_BACKEND = ApexSelectAIBackend(
            upstream_url=UPSTREAM_URL,
            backend=UPSTREAM_BACKEND,
            model=DEFAULT_MODEL,
            api_key=API_KEY,
            thinking_mode=THINKING_MODE,
        )
    return _APEX_BACKEND


def _strip_think_tags(text: str) -> str:
    if not isinstance(text, str):
        return text
    cleaned = THINK_BLOCK_RE.sub("", text)
    if "</think>" in cleaned:
        cleaned = cleaned.split("</think>", 1)[1]
    return cleaned.lstrip()


def _authorized(auth_header: str) -> bool:
    if not API_KEY:
        return True
    if not auth_header:
        return False
    parts = auth_header.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return False
    return hmac.compare_digest(parts[1].strip(), API_KEY)


def _prepare_chat_payload(body: bytes) -> tuple[bytes, bool]:
    try:
        payload = json.loads(body.decode("utf-8"))
    except Exception:
        return body, False

    if not isinstance(payload, dict):
        return body, False

    is_stream = bool(payload.get("stream", False))

    if not payload.get("model"):
        payload["model"] = DEFAULT_MODEL

    if THINKING_MODE == "off":
        if UPSTREAM_BACKEND == "ollama":
            # Ollama OpenAI-compat honors `think: false` (v0.9+) and `reasoning_effort: "none"`.
            payload.setdefault("think", False)
            payload.setdefault("reasoning_effort", "none")
        elif UPSTREAM_BACKEND in ("vllm", "llamacpp"):
            ctk = payload.get("chat_template_kwargs")
            if not isinstance(ctk, dict):
                ctk = {}
            ctk.setdefault("enable_thinking", False)
            payload["chat_template_kwargs"] = ctk

    return json.dumps(payload).encode("utf-8"), is_stream


def _clean_chat_response(body: bytes) -> bytes:
    if THINKING_MODE != "off":
        return body
    try:
        data = json.loads(body.decode("utf-8"))
    except Exception:
        return body

    choices = data.get("choices")
    if isinstance(choices, list):
        for choice in choices:
            msg = choice.get("message") if isinstance(choice, dict) else None
            if isinstance(msg, dict) and isinstance(msg.get("content"), str):
                msg["content"] = _strip_think_tags(msg["content"])

    return json.dumps(data).encode("utf-8")


class ThreadedHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    # On Windows, SO_REUSEADDR permits silent duplicate port binds; disable it on NT.
    allow_reuse_address = os.name != "nt"


class OpenAIAuthProxyHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        sys.stderr.write(f"[proxy] {self.address_string()} - {fmt % args}\n")

    def _send_json(self, status: int, obj: dict):
        raw = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _send_html(self, path: str):
        with open(path, "rb") as f:
            raw = f.read()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _handle_ui_api(self, method: str, parsed, body: bytes | None):
        try:
            be = _get_apex_backend()
            if method == "GET" and parsed.path == "/api/ui/meta":
                self._send_json(200, be.get_meta(self.headers.get("Host", "")))
                return
            if method == "GET" and parsed.path == "/api/ui/table":
                qs = urllib.parse.parse_qs(parsed.query)
                tname = (qs.get("name") or [""])[0]
                self._send_json(200, be.get_table_preview(tname))
                return
            if method == "POST" and parsed.path == "/api/ui/db/connect":
                payload = json.loads((body or b"{}").decode("utf-8"))
                res = be.connect_oracle(
                    user=payload.get("user", ""),
                    password=payload.get("password", ""),
                    dsn=payload.get("dsn", ""),
                    wallet_dir=payload.get("wallet_dir", ""),
                    wallet_password=payload.get("wallet_password", ""),
                    schema=payload.get("schema", ""),
                )
                self._send_json(200, res)
                return
            if method == "POST" and parsed.path == "/api/ui/db/disconnect":
                self._send_json(200, be.disconnect_oracle())
                return
            if method == "POST" and parsed.path == "/api/ui/db/oracle_switch_schema":
                payload = json.loads((body or b"{}").decode("utf-8"))
                self._send_json(200, be.switch_oracle_schema(payload.get("schema", ""), payload.get("search", "")))
                return
            if method == "POST" and parsed.path == "/api/ui/db/switch":
                payload = json.loads((body or b"{}").decode("utf-8"))
                self._send_json(200, be.switch_builtin_db(payload.get("db_id", "")))
                return
            if method == "POST" and parsed.path == "/api/ui/db/connect_sqlite":
                payload = json.loads((body or b"{}").decode("utf-8"))
                self._send_json(
                    200,
                    be.connect_sqlite_file(
                        path=payload.get("path", ""),
                        label=payload.get("label", ""),
                    ),
                )
                return
            if method == "POST" and parsed.path == "/api/ui/db/upload_file":
                payload = json.loads((body or b"{}").decode("utf-8"))
                b64 = payload.get("content_base64") or ""
                if not b64:
                    raise ValueError("content_base64 is required.")
                if "," in b64 and b64.lstrip().startswith("data:"):
                    b64 = b64.split(",", 1)[1]
                raw_bytes = base64.b64decode(b64)
                self._send_json(
                    200,
                    be.import_data_bytes(
                        filename=payload.get("filename", "uploaded_data.csv"),
                        raw_bytes=raw_bytes,
                        label=payload.get("label", ""),
                        mode=payload.get("mode", "replace"),
                        fmt_override=payload.get("format", ""),
                    ),
                )
                return
            if method == "POST" and parsed.path == "/api/ui/db/import_text":
                payload = json.loads((body or b"{}").decode("utf-8"))
                raw_text = payload.get("raw_text") or ""
                if not raw_text.strip():
                    raise ValueError("raw_text is required.")
                fmt = (payload.get("format") or "csv").lower().lstrip(".")
                fname = payload.get("filename") or f"{payload.get('table_name') or 'pasted_data'}.{fmt}"
                self._send_json(
                    200,
                    be.import_data_bytes(
                        filename=fname,
                        raw_bytes=raw_text.encode("utf-8"),
                        label=payload.get("label", ""),
                        mode=payload.get("mode", "replace"),
                        fmt_override=fmt,
                    ),
                )
                return
            if method == "POST" and parsed.path == "/api/ui/report/query":
                payload = json.loads((body or b"{}").decode("utf-8"))
                self._send_json(200, be.run_report_query(payload))
                return
            if method == "POST" and parsed.path == "/api/ui/report/ai_search":
                payload = json.loads((body or b"{}").decode("utf-8"))
                self._send_json(200, be.handle_report_ai_search(payload))
                return
            if method == "POST" and parsed.path == "/api/ui/chat":
                payload = json.loads((body or b"{}").decode("utf-8"))
                self._send_json(200, be.handle_chat(payload))
                return
            self._send_json(404, {"error": f"Unknown UI API route: {parsed.path}"})
        except (ValueError, RuntimeError) as e:
            self._send_json(400, {"error": str(e)})
        except Exception as e:
            self._send_json(500, {"error": str(e)})

    def _handle_proxy(self, method: str):
        parsed = urllib.parse.urlparse(self.path)

        if parsed.path in ("/health", "/healthz"):
            self._send_json(
                200,
                {
                    "status": "ok",
                    "backend": UPSTREAM_BACKEND,
                    "model": DEFAULT_MODEL,
                    "thinking_mode": THINKING_MODE,
                    "auth_enabled": bool(API_KEY),
                    "apex_ui": os.path.isfile(APEX_UI_HTML),
                },
            )
            return

        if method == "GET" and parsed.path in ("/", "/index.html") and os.path.isfile(APEX_UI_HTML):
            self._send_html(APEX_UI_HTML)
            return

        if not _authorized(self.headers.get("Authorization", "")):
            self._send_json(
                401,
                {
                    "error": {
                        "message": "Invalid or missing Bearer API key.",
                        "type": "invalid_request_error",
                        "code": "invalid_api_key",
                    }
                },
            )
            return

        content_length = int(self.headers.get("Content-Length", "0") or "0")
        if parsed.path in ("/api/ui/db/upload_file", "/api/ui/db/import_text") and content_length > 68 * 1024 * 1024:
            self.close_connection = True
            self._send_json(413, {"error": "Import too large. Split the dataset into files of 50 MB or less."})
            return
        body = self.rfile.read(content_length) if content_length > 0 else None

        if parsed.path.startswith("/api/ui/"):
            self._handle_ui_api(method, parsed, body)
            return

        is_chat = parsed.path.endswith("/chat/completions")
        is_stream = False
        if method == "POST" and is_chat and body:
            body, is_stream = _prepare_chat_payload(body)

        upstream_target = f"{UPSTREAM_URL}{self.path}"
        headers = {
            "Accept": self.headers.get("Accept", "application/json"),
        }
        if body is not None:
            headers["Content-Type"] = self.headers.get(
                "Content-Type", "application/json"
            )
        if UPSTREAM_BACKEND == "vllm" and API_KEY:
            headers["Authorization"] = f"Bearer {API_KEY}"

        req = urllib.request.Request(
            upstream_target, data=body, headers=headers, method=method
        )

        try:
            with _UPSTREAM_OPENER.open(req, timeout=REQUEST_TIMEOUT) as resp:
                status = resp.status
                ctype = resp.headers.get("Content-Type", "application/json")
                if is_stream:
                    self.send_response(status)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    while True:
                        chunk = resp.read(4096)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        self.wfile.flush()
                    self.close_connection = True
                    return

                resp_body = resp.read()
                if is_chat and status == 200:
                    resp_body = _clean_chat_response(resp_body)

                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(resp_body)))
                self.end_headers()
                self.wfile.write(resp_body)
        except urllib.error.HTTPError as e:
            err_body = e.read()
            self.send_response(e.code)
            self.send_header(
                "Content-Type", e.headers.get("Content-Type", "application/json")
            )
            self.send_header("Content-Length", str(len(err_body)))
            self.end_headers()
            self.wfile.write(err_body)
        except Exception as e:
            self._send_json(
                502,
                {
                    "error": {
                        "message": f"Upstream error: {e}",
                        "type": "upstream_error",
                    }
                },
            )

    def do_GET(self):
        self._handle_proxy("GET")

    def do_POST(self):
        self._handle_proxy("POST")

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Content-Length", "0")
        self.end_headers()


def main():
    server = ThreadedHTTPServer((PROXY_HOST, PROXY_PORT), OpenAIAuthProxyHandler)
    sys.stderr.write(
        f"[proxy] Listening on http://{PROXY_HOST}:{PROXY_PORT} -> {UPSTREAM_URL} "
        f"(backend={UPSTREAM_BACKEND}, model={DEFAULT_MODEL}, thinking={THINKING_MODE}, "
        f"auth={'enabled' if API_KEY else 'disabled'})\n"
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
