#!/usr/bin/env python3
"""
End-to-end verifier for a local Qwen3.5-9B OpenAI-compatible endpoint
used with Oracle Autonomous Database Select AI & Select AI Agents.

Tests:
  1. GET /health
  2. Auth rejection (401) when Bearer token is omitted
  3. GET /v1/models with Bearer token
  4. POST /v1/chat/completions (basic chat, checks no stray <think> tags)
  5. POST /v1/chat/completions (Oracle Select AI NL2SQL prompt against MOVIESTREAM DDL)
  6. POST /v1/chat/completions (Select AI Agent OpenAI tool-calling prompt)
"""

import argparse
import json
import sys
import time
import urllib.error
import urllib.request


def _request(url: str, method: str = "GET", api_key: str = "", payload: dict = None, timeout: int = 120):
    headers = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode("utf-8")

    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw), time.time() - t0
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            body = json.loads(raw)
        except Exception:
            body = {"raw": raw}
        return e.code, body, time.time() - t0


def main():
    parser = argparse.ArgumentParser(description="Verify local Qwen3.5-9B endpoint for Oracle Select AI")
    parser.add_argument("--base-url", required=True, help="Base URL without /v1 (e.g. https://xxx.trycloudflare.com)")
    parser.add_argument("--api-key", default="", help="Bearer API key (omit when server runs with --no-auth)")
    parser.add_argument("--model", default="Qwen4-35B-A3B-UD-IQ2_XS", help="Model ID (default: Qwen4-35B-A3B-UD-IQ2_XS)")
    args = parser.parse_args()

    base = args.base_url.rstrip("/")
    failures = []

    print(f"[verify] Target: {base} | Model: {args.model}\n")

    # 1. Health check
    code, body, dt = _request(f"{base}/health")
    ok = code == 200 and body.get("status") == "ok"
    print(f"1. GET /health -> HTTP {code} ({dt:.2f}s) | {body}")
    if not ok:
        failures.append("health check failed")

    # 2. Unauthenticated rejection (only when auth is enabled)
    if args.api_key:
        code, body, dt = _request(f"{base}/v1/models", api_key="")
        ok = code == 401
        print(f"2. GET /v1/models (no key) -> HTTP {code} ({dt:.2f}s) | expected 401: {'PASS' if ok else 'FAIL'}")
        if not ok:
            failures.append(f"unauthenticated request returned HTTP {code} instead of 401")
    else:
        print("2. GET /v1/models (no key) -> SKIP (server started with --no-auth)")

    # 3. Authenticated /v1/models
    code, body, dt = _request(f"{base}/v1/models", api_key=args.api_key)
    model_ids = [m.get("id") for m in body.get("data", []) if isinstance(m, dict)] if isinstance(body, dict) else []
    ok = code == 200 and len(model_ids) > 0
    print(f"3. GET /v1/models (auth) -> HTTP {code} ({dt:.2f}s) | models={model_ids}")
    if not ok:
        failures.append("authenticated /v1/models failed")

    # 4. Basic Chat (SELECT AI CHAT equivalent)
    code, body, dt = _request(
        f"{base}/v1/chat/completions",
        method="POST",
        api_key=args.api_key,
        payload={
            "model": args.model,
            "temperature": 0.0,
            "max_tokens": 64,
            "messages": [{"role": "user", "content": "Reply with exactly: SELECT_AI_READY"}],
        },
    )
    content = ""
    if code == 200:
        content = body["choices"][0]["message"].get("content", "").strip()
    ok = code == 200 and "SELECT_AI_READY" in content and "<think>" not in content
    print(f"4. Chat test -> HTTP {code} ({dt:.2f}s) | content={content!r} | {'PASS' if ok else 'FAIL'}")
    if not ok:
        failures.append(f"chat test failed: code={code}, content={content!r}")

    # 5. Oracle Select AI NL2SQL simulation (MOVIESTREAM schema from this repo)
    nl2sql_prompt = (
        "Given an input question, create a syntactically correct Oracle SQL query to run. "
        "Return ONLY the Oracle SQL query without markdown fences or explanations.\n\n"
        "Available Oracle SQL tables:\n"
        'CREATE TABLE "MOVIESTREAM"."GENRE" ("GENRE_ID" NUMBER, "NAME" VARCHAR2(100));\n'
        'CREATE TABLE "MOVIESTREAM"."MOVIES" ("MOVIE_ID" NUMBER, "TITLE" VARCHAR2(200), "YEAR" NUMBER, "GENRE_ID" NUMBER);\n'
        'CREATE TABLE "MOVIESTREAM"."STREAMS" ("CUST_ID" NUMBER, "MOVIE_ID" NUMBER, "DAY_ID" DATE, "GENRE_ID" NUMBER, "SALES" NUMBER);\n\n'
        "Question: Show the top 5 genres by total number of streams."
    )
    code, body, dt = _request(
        f"{base}/v1/chat/completions",
        method="POST",
        api_key=args.api_key,
        payload={
            "model": args.model,
            "temperature": 0.0,
            "max_tokens": 256,
            "messages": [{"role": "user", "content": nl2sql_prompt}],
        },
    )
    sql_out = ""
    if code == 200:
        sql_out = body["choices"][0]["message"].get("content", "").strip()
    upper_sql = sql_out.upper()
    ok = (
        code == 200
        and "SELECT" in upper_sql
        and "STREAMS" in upper_sql
        and "GENRE" in upper_sql
        and ("FETCH FIRST 5" in upper_sql or "ROWNUM" in upper_sql)
        and "<THINK>" not in upper_sql
    )
    print(f"5. Oracle NL2SQL test -> HTTP {code} ({dt:.2f}s) | {'PASS' if ok else 'FAIL'}")
    print(f"   Generated SQL:\n   {sql_out.replace(chr(10), chr(10) + '   ')}")
    if not ok:
        failures.append(f"NL2SQL test did not return expected Oracle SQL: {sql_out!r}")

    # 6. Select AI Agent tool-calling test
    code, body, dt = _request(
        f"{base}/v1/chat/completions",
        method="POST",
        api_key=args.api_key,
        payload={
            "model": args.model,
            "temperature": 0.0,
            "max_tokens": 256,
            "messages": [
                {"role": "system", "content": "You are an Oracle database agent. Always use tools to inspect schemas."},
                {"role": "user", "content": "List the distinct values of the NAME column in the MOVIESTREAM.GENRE table."},
            ],
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": "distinct_values_check",
                        "description": "Retrieve distinct values from a database table column.",
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "schema_name": {"type": "string"},
                                "table_name": {"type": "string"},
                                "column_name": {"type": "string"},
                            },
                            "required": ["schema_name", "table_name", "column_name"],
                        },
                    },
                }
            ],
            "tool_choice": "auto",
        },
    )
    tool_calls = []
    if code == 200:
        tool_calls = body["choices"][0]["message"].get("tool_calls") or []
    ok = code == 200 and len(tool_calls) > 0 and tool_calls[0].get("function", {}).get("name") == "distinct_values_check"
    print(f"6. Agent tool-call test -> HTTP {code} ({dt:.2f}s) | tool_calls={tool_calls} | {'PASS' if ok else 'FAIL'}")
    if not ok:
        failures.append(f"tool-call test failed: code={code}, body={body}")

    print()
    if failures:
        print(f"[verify] FAILED ({len(failures)} issue(s)):")
        for f in failures:
            print(f"  - {f}")
        sys.exit(1)

    print("[verify] ALL 6 CHECKS PASSED — Ready for Oracle Autonomous Database Select AI!")


if __name__ == "__main__":
    main()
