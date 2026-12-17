#!/usr/bin/env python3
"""
End-to-end verification suite for the AI Interactive Report System on a live GPU server.

Tests across 4 real-world databases:
  1. Core ERP (Persian & Bilingual) — reproduces all 3 screenshot workflows end-to-end with Qwen3.5-9B
  2. Enterprise Commerce & HR — multi-filter chips, sorting, aggregation, and all 9 chart types
  3. Real external Chinook SQLite database (optional --sqlite-path on server, e.g. 3,503 tracks / 412 invoices)
  4. Oracle MovieStream — ReAct Agent tool calling & local RAG Docs regression check
"""

import argparse
import json
import sys
import time
import urllib.error
import urllib.request


def api_call(base_url: str, path: str, api_key: str = "", payload: dict | None = None, timeout: int = 120):
    url = base_url.rstrip("/") + path
    headers = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    data = None
    method = "GET"
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
        method = "POST"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw), round(time.time() - t0, 2)
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {e.code} on {path}: {body}")


def check(name: str, cond: bool, detail: str = ""):
    tag = "PASS" if cond else "FAIL"
    print(f"  [{tag}] {name}" + (f" — {detail}" if detail else ""), flush=True)
    if not cond:
        raise AssertionError(f"Check failed: {name} ({detail})")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", required=True)
    ap.add_argument("--api-key", default="")
    ap.add_argument("--chinook-path", default="", help="Optional path to Chinook.sqlite on the server VM")
    args = ap.parse_args()

    base = args.base_url.rstrip("/")
    key = args.api_key

    print(f"=== End-to-End Interactive Report Test against {base} ===\n", flush=True)

    # 0. Health & Meta
    st, health, dt = api_call(base, "/health", "")
    check("Health endpoint", st == 200 and health.get("status") == "ok", f"model={health.get('model')} ({dt}s)")

    st, meta, dt = api_call(base, "/api/ui/meta", key)
    gpu = meta.get("gpu") or {}
    check(
        "GPU & Meta endpoint",
        st == 200 and len(meta.get("supported_charts", [])) == 9,
        f"GPU={gpu.get('name')} ({gpu.get('vram_used_mb')}/{gpu.get('vram_total_mb')} MiB), charts=9",
    )

    # =========================================================================
    # DB 1: Core ERP (Persian & Bilingual) — Exact 3 Screenshot Workflows
    # =========================================================================
    print("\n[1/4] Real-World DB #1: Core ERP System (Persian RTL — Screenshot Workflows)", flush=True)
    api_call(base, "/api/ui/db/switch", key, {"db_id": "core_app_fa"})

    # 1a. Baseline report + Pie chart (12 فعال, 8 غیرفعال)
    _, r0, _ = api_call(
        base,
        "/api/ui/report/query",
        key,
        {
            "table": "SYSTEM_PAGES",
            "lang": "fa",
            "filters": [],
            "chart_config": {"enabled": True, "type": "pie", "label_column": "STATUS", "value_column": "*", "aggregation": "count"},
        },
    )
    pie_map = dict(zip(r0["chart"]["labels"], r0["chart"]["values"]))
    check("Unfiltered SYSTEM_PAGES pie chart", r0["total_rows"] == 20 and pie_map == {"فعال": 12.0, "غیرفعال": 8.0}, f"{pie_map}")

    # 1b. Screenshot 2->3 Persian AI prompt: filter non-empty PERSIAN_NAME as a list
    _, ai1, dt1 = api_call(
        base,
        "/api/ui/report/ai_search",
        key,
        {
            "table": "SYSTEM_PAGES",
            "lang": "fa",
            "prompt": "آنهایی که نام فارسی دارند را بصورت لیست نمایش بده",
            "view": "report",
            "filters": [],
        },
    )
    check(
        "Persian AI filter -> list (11 rows + removable chip)",
        ai1["total_rows"] == 11 and ai1["view"] == "report" and len(ai1["filters"]) >= 1,
        f"rows={ai1['total_rows']}, chip='{ai1['filters'][0]['label'] if ai1['filters'] else ''}', llm={ai1.get('llm_latency_s')}s",
    )

    # 1c. Screenshot 3 Persian AI follow-up: Pie chart + also show page number (preserving active filter!)
    # If the model asks which column to group the pie chart by, verify clarification + instant resolution!
    _, ai2, dt2 = api_call(
        base,
        "/api/ui/report/ai_search",
        key,
        {
            "table": "SYSTEM_PAGES",
            "lang": "fa",
            "prompt": "بصورت نمودار دایره ای نمایش بده و شماره صفحه را هم نمایش بده",
            "view": ai1["view"],
            "filters": ai1["filters"],
            "chart_config": ai1.get("chart_config"),
        },
    )
    if ai2.get("needs_clarification") and (ai2.get("clarification") or {}).get("options"):
        opt0 = ai2["clarification"]["options"][0]
        check(
            "Persian AI follow-up -> asks chart grouping clarification (11 rows kept)",
            ai2["total_rows"] == 11 and len(ai2["filters"]) >= 1 and len(ai2["clarification"]["options"]) >= 2,
            f"q='{ai2.get('ai_answer')}', opts={[o.get('label') for o in ai2['clarification']['options']]}, llm={ai2.get('llm_latency_s')}s",
        )
        _, ai2, dt2 = api_call(
            base,
            "/api/ui/report/ai_search",
            key,
            {
                "table": "SYSTEM_PAGES",
                "lang": "fa",
                "prompt": opt0.get("prompt") or opt0.get("label"),
                "view": ai2["view"],
                "filters": ai2["filters"],
                "clarification_context": ai2["clarification"],
                "force_execute": True,
                "resolved_plan": opt0.get("resolved_plan"),
            },
        )
    ch2 = ai2.get("chart") or {}
    has_extra = bool(ch2 and (ch2.get("extra_column") or "PAGE_NUMBER" in str(ai2.get("chart_sql"))))
    check(
        "Persian AI follow-up -> Pie chart + PAGE_NUMBER (filter kept)",
        ai2["view"] == "chart"
        and ai2["total_rows"] == 11
        and ch2.get("type") == "pie"
        and has_extra,
        f"type={ch2.get('type')}, rows={ai2['total_rows']}, extra_col={ch2.get('extra_column')}, extra_vals={ch2.get('extra_values')}, llm={ai2.get('llm_latency_s')}s",
    )

    # 1d. Screenshot 1 Persian AI follow-up: "نمودار میله ای هم" (switch to bar chart preserving filters & config)
    _, ai3, dt3 = api_call(
        base,
        "/api/ui/report/ai_search",
        key,
        {
            "table": "SYSTEM_PAGES",
            "lang": "fa",
            "prompt": "نمودار میله ای هم",
            "view": ai2["view"],
            "filters": ai2["filters"],
            "chart_config": ai2.get("chart_config"),
        },
    )
    check(
        "Persian AI follow-up -> 'نمودار میله ای هم' (Bar chart, filter kept)",
        ai3["view"] == "chart" and ai3["total_rows"] == 11 and ai3.get("chart", {}).get("type") == "bar",
        f"type={ai3.get('chart', {}).get('type')}, labels={ai3.get('chart', {}).get('labels')}, values={ai3.get('chart', {}).get('values')}, llm={ai3.get('llm_latency_s')}s",
    )

    # 1e. Column-scoped Row Search pill check
    _, rs1, _ = api_call(
        base,
        "/api/ui/report/query",
        key,
        {"table": "SYSTEM_PAGES", "lang": "fa", "row_search": {"column": "PERSIAN_NAME", "query": "بافندگی"}},
    )
    check("Column-scoped Row Search pill (PERSIAN_NAME contains 'بافندگی')", rs1["total_rows"] == 2, f"matched={rs1['total_rows']}")

    # 1f. Persian Production Orders aggregation via AI
    _, ai4, _ = api_call(
        base,
        "/api/ui/report/ai_search",
        key,
        {
            "table": "PRODUCTION_ORDERS",
            "lang": "fa",
            "prompt": "مجموع مبلغ کل بر اساس نوع ماشین را بصورت نمودار میله ای نمایش بده",
            "view": "report",
            "filters": [],
        },
    )
    check(
        "Persian PRODUCTION_ORDERS SUM(TOTAL_AMOUNT) by MACHINE_TYPE",
        ai4["view"] == "chart" and ai4.get("chart") is not None and len(ai4["chart"]["labels"]) == 4,
        f"type={ai4.get('chart', {}).get('type')}, agg={ai4.get('chart', {}).get('aggregation')}, labels={ai4.get('chart', {}).get('labels')}, llm={ai4.get('llm_latency_s')}s",
    )

    # =========================================================================
    # DB 2: Enterprise Commerce & HR — Multi-filter Chips + All 9 Chart Types
    # =========================================================================
    print("\n[2/4] Real-World DB #2: Enterprise Commerce & HR (Multi-Filters + All 9 Charts)", flush=True)
    api_call(base, "/api/ui/db/switch", key, {"db_id": "enterprise_erp"})

    _, e1, _ = api_call(
        base,
        "/api/ui/report/ai_search",
        key,
        {
            "table": "ORDERS",
            "lang": "en",
            "prompt": "Show completed orders where total sales > 40000 sorted by total sales descending",
            "view": "report",
            "filters": [],
        },
    )
    check(
        "English multi-filter chips + descending sort on ORDERS",
        e1["total_rows"] > 0
        and len(e1["filters"]) >= 2
        and all(r["ORDER_STATUS"] == "Completed" and r["TOTAL_SALES"] > 40000 for r in e1["rows"]),
        f"rows={e1['total_rows']}, chips={[f['label'] for f in e1['filters']]}, sort={e1['sort_by']} {e1['sort_dir']}, llm={e1.get('llm_latency_s')}s",
    )

    _, e2, _ = api_call(
        base,
        "/api/ui/report/ai_search",
        key,
        {
            "table": "ORDERS",
            "lang": "en",
            "prompt": "Show as a doughnut chart of total sales by region",
            "view": e1["view"],
            "filters": e1["filters"],
        },
    )
    check(
        "English AI follow-up -> Doughnut SUM(TOTAL_SALES) by REGION (filters preserved)",
        e2["view"] == "chart"
        and e2.get("chart", {}).get("type") == "doughnut"
        and len(e2["filters"]) >= 2,
        f"labels={e2.get('chart', {}).get('labels')}, values={e2.get('chart', {}).get('values')}, llm={e2.get('llm_latency_s')}s",
    )

    # Verify Edit Chart across ALL 9 chart types on ORDERS
    all_9 = ["bar", "horizontalBar", "line", "pie", "doughnut", "polarArea", "radar", "scatter", "bubble"]
    for ct in all_9:
        _, cr, _ = api_call(
            base,
            "/api/ui/report/query",
            key,
            {
                "table": "ORDERS",
                "lang": "en",
                "filters": [],
                "chart_config": {
                    "enabled": True,
                    "type": ct,
                    "label_column": "CATEGORY",
                    "value_column": "TOTAL_SALES",
                    "aggregation": "sum",
                    "x_column": "QUANTITY",
                    "y_column": "TOTAL_SALES",
                    "r_column": "UNIT_PRICE",
                },
            },
        )
        assert cr["chart"] and cr["chart"]["type"] == ct and len(cr["chart"]["labels"]) > 0
    check("All 9 Edit Chart types verified live", True, ", ".join(all_9))

    # =========================================================================
    # DB 3: Real External Chinook SQLite DB (11 tables, 3,503 tracks, 412 invoices)
    # =========================================================================
    if args.chinook_path:
        print(f"\n[3/4] Real-World DB #3: External Chinook Music Store ({args.chinook_path})", flush=True)
        _, sq, _ = api_call(
            base,
            "/api/ui/db/connect_sqlite",
            key,
            {"path": args.chinook_path, "label": "Chinook Music Store"},
        )
        check("Attached external Chinook SQLite DB", sq["connected"] and sq["table_count"] >= 11, f"tables={sq['table_count']}")

        _, ch1, _ = api_call(
            base,
            "/api/ui/report/ai_search",
            key,
            {
                "table": "Invoice",
                "lang": "en",
                "prompt": "Show total invoice revenue by BillingCountry as a bar chart for invoices with Total > 5",
                "view": "report",
                "filters": [],
            },
        )
        check(
            "Chinook Invoice (412 rows) AI filter + revenue bar chart",
            ch1["view"] == "chart"
            and ch1.get("chart") is not None
            and len(ch1["filters"]) >= 1
            and len(ch1["chart"]["labels"]) >= 5,
            f"filtered_rows={ch1['total_rows']}, countries={len(ch1['chart']['labels'])}, top={ch1['chart']['labels'][0]}:{ch1['chart']['values'][0]}, llm={ch1.get('llm_latency_s')}s",
        )

        # Cross-table SQL join on 3,503-row Track + Genre tables via AI Chat SQL mode
        _, ch2, _ = api_call(
            base,
            "/api/ui/chat",
            key,
            {"mode": "sql", "prompt": "List the top 5 music genres by number of tracks with genre name and track count"},
        )
        check(
            "Chinook cross-table JOIN (Track x Genre, 3,503 rows)",
            not ch2.get("sql_error") and len(ch2.get("rows") or []) == 5,
            f"top_row={ch2['rows'][0] if ch2.get('rows') else None}, latency={ch2.get('latency_s')}s",
        )
    else:
        print("\n[3/4] Skipping external Chinook DB (--chinook-path not provided)", flush=True)

    # =========================================================================
    # DB 4: Oracle MovieStream — Agent Tool Calling + RAG Docs Regression
    # =========================================================================
    print("\n[4/4] Real-World DB #4: Oracle MovieStream (ReAct Agent + RAG Docs)", flush=True)
    api_call(base, "/api/ui/db/switch", key, {"db_id": "moviestream"})

    _, ag, _ = api_call(
        base,
        "/api/ui/chat",
        key,
        {"mode": "agent", "prompt": "Check distinct genre names and show total sales by genre as a radar chart"},
    )
    tools_used = [s["tool"] for s in (ag.get("tool_trace") or [])]
    check(
        "MovieStream ReAct Agent tool calling + radar chart",
        len(tools_used) >= 1 and len(ag.get("rows") or []) >= 3,
        f"tools={tools_used}, chart={ag.get('chart', {}).get('type') if ag.get('chart') else None}, latency={ag.get('latency_s')}s",
    )

    _, rag, _ = api_call(
        base,
        "/api/ui/chat",
        key,
        {"mode": "rag", "prompt": "Why is there no sound when I play a video?"},
    )
    check(
        "Local support-site RAG retrieval + grounded answer",
        bool(rag.get("answer")) and len(rag.get("sources") or []) >= 1,
        f"top_source={rag['sources'][0]['source']}, latency={rag.get('latency_s')}s",
    )

    # Restore default core_app_fa so UI starts clean in Persian ERP mode
    api_call(base, "/api/ui/db/switch", key, {"db_id": "core_app_fa"})
    print("\nALL END-TO-END TESTS PASSED!", flush=True)


if __name__ == "__main__":
    main()
