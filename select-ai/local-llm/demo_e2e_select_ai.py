#!/usr/bin/env python3
"""
Standalone End-to-End Select AI Sample Harness (No Cloud ADB Required)

Runs all major Oracle Select AI workflows from this repository against your live
local/Colab Qwen3.5-9B HTTPS endpoint using:
  - A local SQLite database seeded with the repo's MovieStream schema & CSV data
  - A local RAG index built from select-ai/sql/support-site/*.html
  - Real OpenAI-compatible /v1/chat/completions calls (NL2SQL, RAG, AI SQL Function, ReAct Agent)

Usage:
  # Auto-reads /tmp/qwen35-t4_endpoint.json (created by deploy_colab.sh)
  python3 select-ai/local-llm/demo_e2e_select_ai.py

  # Or pass endpoint explicitly
  python3 select-ai/local-llm/demo_e2e_select_ai.py \
    --base-url https://your-host.trycloudflare.com \
    --api-key sk-local-... \
    --model qwen3.5:9b

  # Ask a custom question interactively
  python3 select-ai/local-llm/demo_e2e_select_ai.py --mode nl2sql --prompt "Which movies based on books were released in 2021?"
  python3 select-ai/local-llm/demo_e2e_select_ai.py --mode rag --prompt "My video keeps buffering on Wi-Fi"
  python3 select-ai/local-llm/demo_e2e_select_ai.py --mode agent --prompt "Check the date range of streams and show total sales by genre"
"""

import argparse
import csv
import glob
import html
import json
import math
import os
import re
import sqlite3
import sys
import time
import urllib.request
from collections import Counter

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SUPPORT_SITE_DIR = os.path.join(REPO_ROOT, "select-ai", "sql", "support-site")
BOOK_CSV_PATH = os.path.join(
    REPO_ROOT, "select-ai", "sql", "data", "movie_from_book", "movie_from_book.csv"
)

SCHEMA_DDL = """
CREATE TABLE GENRE (
    GENRE_ID INTEGER PRIMARY KEY,
    NAME TEXT NOT NULL -- Genre display name (e.g., Action, Drama, Sci-Fi, Comedy, Crime)
);

CREATE TABLE MOVIES (
    MOVIE_ID INTEGER PRIMARY KEY,
    TITLE TEXT NOT NULL,
    YEAR INTEGER,
    GENRE_ID INTEGER REFERENCES GENRE(GENRE_ID),
    AWARDS TEXT,
    STUDIO TEXT
);

CREATE TABLE ACTORS (
    ACTOR_ID INTEGER PRIMARY KEY,
    MOVIE_ID INTEGER REFERENCES MOVIES(MOVIE_ID),
    ACTOR_NAME TEXT NOT NULL
);

CREATE TABLE CUSTOMER (
    CUST_ID INTEGER PRIMARY KEY,
    FIRST_NAME TEXT,
    LAST_NAME TEXT,
    COUNTRY TEXT,
    AGE INTEGER
);

CREATE TABLE STREAMS (
    STREAM_ID INTEGER PRIMARY KEY, -- Each row represents 1 stream event (use COUNT(*) for total streams)
    CUST_ID INTEGER REFERENCES CUSTOMER(CUST_ID),
    MOVIE_ID INTEGER REFERENCES MOVIES(MOVIE_ID),
    GENRE_ID INTEGER REFERENCES GENRE(GENRE_ID),
    DAY_ID TEXT, -- ISO date YYYY-MM-DD
    SALES REAL   -- Revenue in USD (use SUM(SALES) for total revenue/sales)
);

CREATE TABLE MOVIE_FROM_BOOK (
    MOVIE_NAME TEXT,
    MOVIE_RELEASE_DATE TEXT,
    BOOK_NAME TEXT,
    BOOK_PUBLISHED_DATE TEXT,
    DESCRIPTION TEXT
);
""".strip()


def build_sample_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.executescript(SCHEMA_DDL)

    genres = [
        (1, "Drama"),
        (2, "Sci-Fi"),
        (3, "Crime"),
        (4, "Comedy"),
        (5, "Action"),
    ]
    cur.executemany("INSERT INTO GENRE VALUES (?, ?)", genres)

    movies = [
        (101, "Forrest Gump", 1994, 1, "Academy Award Best Picture", "Paramount"),
        (102, "Saving Private Ryan", 1998, 5, "Academy Award Best Director", "Amblin Entertainment"),
        (103, "Cast Away", 2000, 1, "Academy Award Nominee", "20th Century Fox"),
        (104, "Dune", 2021, 2, "Academy Award Best Cinematography", "Legendary"),
        (105, "Ocean's Eleven", 2001, 3, "None", "Warner Bros"),
        (106, "Jurassic Park", 1993, 2, "Academy Award Best Visual Effects", "Amblin Entertainment"),
        (107, "The Grand Budapest Hotel", 2014, 4, "Academy Award Best Production Design", "Fox Searchlight"),
        (108, "House of Gucci", 2021, 3, "None", "MGM"),
    ]
    cur.executemany("INSERT INTO MOVIES VALUES (?, ?, ?, ?, ?, ?)", movies)

    actors = [
        (1, 101, "Tom Hanks"),
        (2, 102, "Tom Hanks"),
        (3, 103, "Tom Hanks"),
        (4, 104, "Timothee Chalamet"),
        (5, 105, "George Clooney"),
        (6, 105, "Brad Pitt"),
        (7, 106, "Sam Neill"),
        (8, 107, "Ralph Fiennes"),
        (9, 108, "Lady Gaga"),
    ]
    cur.executemany("INSERT INTO ACTORS VALUES (?, ?, ?)", actors)

    customers = [
        (1, "Alice", "Chen", "United States", 34),
        (2, "Marco", "Rossi", "Italy", 41),
        (3, "Priya", "Patel", "United Kingdom", 29),
        (4, "Liam", "O'Connor", "Ireland", 37),
        (5, "Sofia", "Martinez", "Spain", 26),
    ]
    cur.executemany("INSERT INTO CUSTOMER VALUES (?, ?, ?, ?, ?)", customers)

    streams = [
        # Forrest Gump (Drama) - 4 streams
        (1, 1, 101, 1, "2026-01-05", 3.99),
        (2, 2, 101, 1, "2026-01-12", 3.99),
        (3, 3, 101, 1, "2026-02-01", 3.99),
        (4, 4, 101, 1, "2026-02-14", 3.99),
        # Saving Private Ryan (Action) - 3 streams
        (5, 1, 102, 5, "2026-01-20", 3.99),
        (6, 2, 102, 5, "2026-02-18", 3.99),
        (7, 5, 102, 5, "2026-03-02", 3.99),
        # Cast Away (Drama) - 2 streams
        (8, 3, 103, 1, "2026-02-10", 2.99),
        (9, 4, 103, 1, "2026-03-08", 2.99),
        # Dune (Sci-Fi) - 5 streams
        (10, 1, 104, 2, "2026-01-09", 4.99),
        (11, 2, 104, 2, "2026-01-15", 4.99),
        (12, 3, 104, 2, "2026-02-22", 4.99),
        (13, 4, 104, 2, "2026-03-01", 4.99),
        (14, 5, 104, 2, "2026-03-19", 4.99),
        # Ocean's Eleven (Crime) - 2 streams
        (15, 2, 105, 3, "2026-02-05", 2.99),
        (16, 5, 105, 3, "2026-03-11", 2.99),
        # Jurassic Park (Sci-Fi) - 2 streams
        (17, 1, 106, 2, "2026-02-28", 3.99),
        (18, 3, 106, 2, "2026-03-15", 3.99),
        # Grand Budapest Hotel (Comedy) - 1 stream
        (19, 4, 107, 4, "2026-03-21", 2.99),
        # House of Gucci (Crime) - 1 stream
        (20, 5, 108, 3, "2026-03-25", 3.99),
    ]
    cur.executemany("INSERT INTO STREAMS VALUES (?, ?, ?, ?, ?, ?)", streams)

    if os.path.exists(BOOK_CSV_PATH):
        with open(BOOK_CSV_PATH, newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                cur.execute(
                    "INSERT INTO MOVIE_FROM_BOOK VALUES (?, ?, ?, ?, ?)",
                    (
                        row["movie_name"],
                        row["movie_release_date"],
                        row["book_name"],
                        row["book_published_date"],
                        row["description"],
                    ),
                )

    conn.commit()
    return conn


def load_rag_chunks() -> list[dict]:
    chunks = []
    for path in sorted(glob.glob(os.path.join(SUPPORT_SITE_DIR, "*.html"))):
        fname = os.path.basename(path)
        if fname == "index.html":
            continue
        raw = open(path, encoding="utf-8").read()
        # Extract each <h2>...</h2><p>...</p> troubleshooting entry as a clean RAG chunk
        pairs = re.findall(r"<h2[^>]*>(.*?)</h2>\s*<p[^>]*>(.*?)</p>", raw, flags=re.S | re.I)
        for title, body in pairs:
            clean_title = html.unescape(re.sub(r"<[^>]+>", "", title)).strip()
            clean_body = html.unescape(re.sub(r"<[^>]+>", "", body)).strip()
            chunks.append(
                {
                    "source": fname,
                    "title": clean_title,
                    "text": f"{clean_title}\n{clean_body}",
                }
            )
    return chunks


def _tokenize(text: str) -> list[str]:
    tokens = re.findall(r"[a-z0-9]+", text.lower())
    # Lightweight synonym expansion so natural-language queries match support docs well
    synonyms = {
        "hear": ["sound", "audio", "volume", "muted"],
        "lips": ["audio", "sync", "sound"],
        "quiet": ["sound", "volume", "muted"],
        "slow": ["buffers", "buffering", "bandwidth", "stutters"],
        "frozen": ["freezes", "playback"],
        "charge": ["billing", "payment", "invoice"],
        "login": ["password", "sign", "account"],
    }
    expanded = list(tokens)
    for t in tokens:
        expanded.extend(synonyms.get(t, []))
    return expanded


def retrieve_chunks(chunks: list[dict], query: str, top_k: int = 3) -> list[dict]:
    doc_tokens = [_tokenize(c["text"]) for c in chunks]
    df = Counter()
    for toks in doc_tokens:
        for t in set(toks):
            df[t] += 1
    n_docs = max(len(chunks), 1)

    def tfidf(toks):
        tf = Counter(toks)
        return {t: (1 + math.log(cnt)) * math.log((n_docs + 1) / (df.get(t, 0) + 1)) for t, cnt in tf.items()}

    q_vec = tfidf(_tokenize(query))
    q_norm = math.sqrt(sum(v * v for v in q_vec.values())) or 1.0

    scored = []
    for chunk, toks in zip(chunks, doc_tokens):
        d_vec = tfidf(toks)
        d_norm = math.sqrt(sum(v * v for v in d_vec.values())) or 1.0
        dot = sum(q_vec[t] * d_vec.get(t, 0.0) for t in q_vec)
        score = dot / (q_norm * d_norm)
        scored.append((score, chunk))

    scored.sort(key=lambda x: x[0], reverse=True)
    return [c for _, c in scored[:top_k]]


class LLMClient:
    def __init__(self, base_url: str, api_key: str, model: str):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model

    def chat(self, messages: list[dict], tools: list[dict] = None, temperature: float = 0.0, max_tokens: int = 512) -> tuple[dict, float]:
        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"

        req = urllib.request.Request(
            f"{self.base_url}/v1/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        t0 = time.time()
        with urllib.request.urlopen(req, timeout=180) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return data["choices"][0]["message"], time.time() - t0


def _strip_sql_fences(sql: str) -> str:
    sql = sql.strip()
    sql = re.sub(r"^```(?:sql)?\s*", "", sql, flags=re.I)
    sql = re.sub(r"\s*```$", "", sql)
    return sql.strip()


def run_nl2sql(client: LLMClient, conn: sqlite3.Connection, question: str, narrate: bool = True):
    prompt = (
        "You are an expert SQL generator (SQLite dialect). "
        "Generate a single read-only SELECT query using ONLY the tables and columns below. "
        "Return ONLY the raw SQL query with no markdown fences and no explanation.\n\n"
        f"{SCHEMA_DDL}\n\n"
        f"Question: {question}"
    )
    msg, dt = client.chat([{"role": "user", "content": prompt}], max_tokens=256)
    sql = _strip_sql_fences(msg.get("content", ""))
    print(f"  [SHOWSQL] ({dt:.2f}s)\n    " + sql.replace("\n", "\n    "))

    cur = conn.execute(sql)
    rows = [dict(r) for r in cur.fetchall()]
    print(f"  [RUNSQL] Returned {len(rows)} row(s): {json.dumps(rows)}")

    if narrate:
        nar_prompt = (
            f"User question: {question}\n"
            f"SQL result rows (JSON): {json.dumps(rows)}\n"
            "Write a concise 1-2 sentence natural-language answer based strictly on these rows."
        )
        nmsg, ndt = client.chat([{"role": "user", "content": nar_prompt}], max_tokens=160)
        print(f"  [NARRATE] ({ndt:.2f}s) {nmsg.get('content', '').strip()}")
    return rows


def run_rag(client: LLMClient, chunks: list[dict], question: str):
    hits = retrieve_chunks(chunks, question, top_k=3)
    context = "\n\n".join(f"[Source: {h['source']}]\n{h['text']}" for h in hits)
    labels = [f"{h['source']}: {h['title']}" for h in hits]
    print(f"  [RETRIEVED] {labels}")
    msg, dt = client.chat(
        [
            {
                "role": "system",
                "content": (
                    "You are Oracle MovieStream Customer Support. Answer the user's question "
                    "using ONLY the retrieved support documentation below, and cite the source filename."
                ),
            },
            {
                "role": "user",
                "content": f"Retrieved Support Docs:\n{context}\n\nCustomer Question: {question}",
            },
        ],
        max_tokens=256,
    )
    print(f"  [RAG NARRATE] ({dt:.2f}s)\n    " + msg.get("content", "").strip().replace("\n", "\n    "))


def run_ai_sql_function(client: LLMClient):
    support_chat = (
        "Customer: Hi, I tried watching Dune last night on my smart TV and the video kept buffering every 10 seconds. "
        "Support: Sorry to hear that! Let's check your Wi-Fi speed and lower the resolution setting. "
        "Customer: Lowering to 1080p fixed the stuttering immediately, thanks so much!"
    )
    prompt = json.dumps(
        {
            "task": "Summarize the support chat in 2 sentences and return customer_sentiment (Positive/Neutral/Negative) as a JSON object with keys 'summary' and 'customer_sentiment'.",
            "support_chat": support_chat,
        }
    )
    msg, dt = client.chat([{"role": "user", "content": prompt}], max_tokens=256)
    print(f"  [AI SQL FUNCTION] ({dt:.2f}s)\n    " + msg.get("content", "").strip().replace("\n", "\n    "))


def run_agent(client: LLMClient, conn: sqlite3.Connection, question: str):
    tools = [
        {
            "type": "function",
            "function": {
                "name": "distinct_values_check",
                "description": "List distinct values of a column in a MovieStream table.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "table_name": {"type": "string"},
                        "column_name": {"type": "string"},
                    },
                    "required": ["table_name", "column_name"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "range_values_check",
                "description": "Get MIN and MAX values of a numeric or date column in a MovieStream table.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "table_name": {"type": "string"},
                        "column_name": {"type": "string"},
                    },
                    "required": ["table_name", "column_name"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "execute_sql",
                "description": "Run a read-only SQLite SELECT query against the MovieStream database.",
                "parameters": {
                    "type": "object",
                    "properties": {"query": {"type": "string"}},
                    "required": ["query"],
                },
            },
        },
    ]

    valid_tables = {"GENRE", "MOVIES", "ACTORS", "CUSTOMER", "STREAMS", "MOVIE_FROM_BOOK"}

    def exec_tool(name: str, args: dict) -> str:
        try:
            if name == "distinct_values_check":
                tbl = args["table_name"].upper()
                col = re.sub(r"[^A-Z0-9_]", "", args["column_name"].upper())
                if tbl not in valid_tables:
                    return json.dumps({"error": f"Unknown table {tbl}"})
                rows = [r[0] for r in conn.execute(f"SELECT DISTINCT {col} FROM {tbl} ORDER BY 1").fetchall()]
                return json.dumps({"table": tbl, "column": col, "distinct_values": rows})
            elif name == "range_values_check":
                tbl = args["table_name"].upper()
                col = re.sub(r"[^A-Z0-9_]", "", args["column_name"].upper())
                if tbl not in valid_tables:
                    return json.dumps({"error": f"Unknown table {tbl}"})
                row = conn.execute(f"SELECT MIN({col}) AS min_val, MAX({col}) AS max_val FROM {tbl}").fetchone()
                return json.dumps({"table": tbl, "column": col, "min": row[0], "max": row[1]})
            elif name == "execute_sql":
                q = _strip_sql_fences(args["query"])
                if not q.upper().startswith("SELECT"):
                    return json.dumps({"error": "Only SELECT queries are permitted"})
                rows = [dict(r) for r in conn.execute(q).fetchall()]
                return json.dumps({"rows": rows})
            return json.dumps({"error": f"Unknown tool {name}"})
        except Exception as e:
            return json.dumps({"error": str(e)})

    messages = [
        {
            "role": "system",
            "content": (
                "You are the Oracle AI Database Data Retrieval Agent. Use the provided tools "
                "(distinct_values_check, range_values_check, execute_sql) to answer accurately.\n"
                f"Schema:\n{SCHEMA_DDL}"
            ),
        },
        {"role": "user", "content": question},
    ]

    for step in range(1, 5):
        msg, dt = client.chat(messages, tools=tools, max_tokens=384)
        tool_calls = msg.get("tool_calls") or []
        if not tool_calls:
            print(f"  [AGENT FINAL] (step {step}, {dt:.2f}s)\n    " + msg.get("content", "").strip().replace("\n", "\n    "))
            return
        messages.append(msg)
        for tc in tool_calls:
            fn = tc["function"]["name"]
            raw_args = tc["function"].get("arguments", "{}")
            args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
            result = exec_tool(fn, args)
            print(f"  [AGENT TOOL step {step}] ({dt:.2f}s) {fn}({args}) -> {result}")
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc.get("id", f"call_{step}"),
                    "name": fn,
                    "content": result,
                }
            )


def main():
    parser = argparse.ArgumentParser(description="Standalone end-to-end Select AI demo using live Qwen3.5-9B")
    parser.add_argument("--state-file", default="/tmp/qwen35-t4_endpoint.json", help="Endpoint JSON from deploy_colab.sh")
    parser.add_argument("--base-url", default="", help="Override HTTPS base URL")
    parser.add_argument("--api-key", default="", help="Override Bearer API key")
    parser.add_argument("--model", default="", help="Override model ID")
    parser.add_argument("--mode", choices=["all", "nl2sql", "rag", "agent", "chat"], default="all")
    parser.add_argument("--prompt", default="", help="Custom prompt for single-mode execution")
    args = parser.parse_args()

    base_url, api_key, model = args.base_url, args.api_key, args.model
    if (not base_url or not api_key) and os.path.exists(args.state_file):
        info = json.load(open(args.state_file))
        base_url = base_url or info["base_url"]
        api_key = api_key or info["api_key"]
        model = model or info["model"]

    if not base_url or not api_key:
        print("[error] Provide --base-url and --api-key (or run deploy_colab.sh first).", file=sys.stderr)
        sys.exit(1)
    model = model or "qwen3.5:9b"

    conn = build_sample_db()
    chunks = load_rag_chunks()
    client = LLMClient(base_url, api_key, model)

    print("========================================================================")
    print(f" End-to-End Select AI Sample Demo | Model: {model}")
    print(f" Endpoint: {base_url}")
    print(f" Local Sample DB: MovieStream (6 tables) | RAG Docs: {len(chunks)} chunks")
    print("========================================================================\n")

    if args.mode == "nl2sql":
        run_nl2sql(client, conn, args.prompt or "What are our total streams broken out by genre?")
    elif args.mode == "rag":
        run_rag(client, chunks, args.prompt or "George Clooney lips are moving but I can not hear him")
    elif args.mode == "agent":
        run_agent(client, conn, args.prompt or "What is the date range of streams and which genre earned the highest sales?")
    elif args.mode == "chat":
        msg, dt = client.chat([{"role": "user", "content": args.prompt or "Explain Oracle Select AI in 2 sentences."}])
        print(f"  [CHAT] ({dt:.2f}s) {msg.get('content', '').strip()}")
    else:
        print("--- 1. Select AI NL2SQL (SHOWSQL -> RUNSQL -> NARRATE) ---")
        run_nl2sql(client, conn, "What are our total streams broken out by genre?")
        print("\n--- 2. Select AI Multi-Table Join NL2SQL ---")
        run_nl2sql(client, conn, "What are total streams by movie for Tom Hanks movies?")
        print("\n--- 3. Select AI RAG (Repo support-site/*.html) ---")
        run_rag(client, chunks, "George Clooney lips are moving but I can not hear him")
        print("\n--- 4. Select AI SQL Function (Summarize & Sentiment JSON) ---")
        run_ai_sql_function(client)
        print("\n--- 5. Select AI Agent (Multi-Step ReAct Tool Calling) ---")
        run_agent(client, conn, "Check the date range of streams and tell me which genre has the highest total sales.")
        print("\n========================================================================")
        print(" ALL 5 END-TO-END SELECT AI SAMPLE WORKFLOWS COMPLETED SUCCESSFULLY!")
        print("========================================================================")


if __name__ == "__main__":
    main()
