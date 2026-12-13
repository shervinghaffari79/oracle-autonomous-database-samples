#!/usr/bin/env python3
"""
Backend engine for the Local Qwen3.5-9B SQL & AI Assistant.

Database modes:
  1. Real Oracle Database (via `pip install oracledb` in pure-Python thin mode — no Instant Client needed).
     Connect via env vars (ORACLE_USER, ORACLE_PASSWORD, ORACLE_DSN, optional ORACLE_WALLET_DIR / ORACLE_WALLET_PASSWORD)
     OR at runtime from the UI's "Connect Oracle DB" dialog.
  2. Built-in Sample DB (in-memory SQLite MovieStream schema) when no Oracle DB is connected,
     so you can test NL2SQL, Agents, RAG, and all 9 chart types immediately.
"""

import csv
import datetime
import decimal
import glob
import html
import json
import math
import os
import re
import sqlite3
import subprocess
import threading
import time
import urllib.request
from collections import Counter

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

SAMPLE_SCHEMA_DDL = """
CREATE TABLE GENRE (
    GENRE_ID INTEGER PRIMARY KEY,
    NAME TEXT NOT NULL -- Genre display name (Action, Comedy, Crime, Drama, Sci-Fi)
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
    STREAM_ID INTEGER PRIMARY KEY, -- Each row is 1 stream event (use COUNT(*) for total streams)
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

SAMPLE_TABLES = ("GENRE", "MOVIES", "ACTORS", "CUSTOMER", "STREAMS", "MOVIE_FROM_BOOK")

FALLBACK_BOOKS = [
    ("Dune", "2021-10-22", "Dune", "1965-08-01", "A young nobleman leads nomadic tribes in a battle to control a desert planet with a valuable spice."),
    ("The Power of the Dog", "2021-12-01", "The Power of the Dog", "1967-01-01", "A rancher psychologically torments his brother's new wife and her son until long-hidden secrets come to light."),
    ("House of Gucci", "2021-11-24", "The House of Gucci", "2001-10-09", "The true story of how Patrizia Reggiani plotted to kill her husband Maurizio Gucci."),
    ("The Last Duel", "2021-10-15", "The Last Duel", "2004-09-15", "King Charles VI declares that Knight Jean de Carrouges settle his dispute with his squire by challenging him to a duel."),
    ("Nightmare Alley", "2021-12-17", "Nightmare Alley", "1946-09-01", "A manipulative carnival worker teams up with a female psychiatrist to trick people into giving them money."),
    ("Death on the Nile", "2022-02-11", "Death on the Nile", "1937-11-01", "Detective Hercule Poirot investigates the murder of a young heiress aboard a cruise ship on the Nile River."),
    ("The Lost Daughter", "2021-12-31", "The Lost Daughter", "2006-10-01", "A woman's beach vacation takes a dark turn when she begins to confront the troubles of her past."),
    ("The Dig", "2021-01-29", "The Dig", "2007-05-10", "An archaeologist embarks on the historically important excavation of Sutton Hoo in 1938."),
    ("Passing", "2021-11-10", "Passing", "1929-04-01", "Two African American women who can pass as white choose to live on opposite sides of the color line in 1920s New York."),
    ("The White Tiger", "2021-01-22", "The White Tiger", "2008-10-01", "An ambitious Indian driver uses his wit and cunning to escape from poverty and rise to the top."),
]

FALLBACK_RAG_CHUNKS = [
    {
        "source": "playback-issues.html",
        "title": "Issue: No Sound in Video",
        "text": "Issue: No Sound in Video\nSolution: First, check that your device's volume is turned up and not muted. Ensure that the video player volume is also turned up. If you're using external speakers or headphones, make sure they are properly connected. Restart the video and try playing a different video to see if the issue persists.",
    },
    {
        "source": "playback-issues.html",
        "title": "Issue: Video Buffers Frequently",
        "text": "Issue: Video Buffers Frequently\nSolution: Check your internet connection for sufficient bandwidth, lower the video resolution in player settings, close bandwidth-heavy apps, or restart your modem/router.",
    },
    {
        "source": "network-issues.html",
        "title": "Issue: Slow Streaming Speeds on Wi-Fi",
        "text": "Issue: Slow Streaming Speeds on Wi-Fi\nSolution: Move closer to your Wi-Fi router, switch to 5 GHz or wired Ethernet, and verify at least 5 Mbps for HD or 25 Mbps for 4K playback.",
    },
]

SUPPORTED_CHART_TYPES = (
    "bar",
    "horizontalBar",
    "line",
    "pie",
    "doughnut",
    "radar",
    "polarArea",
    "scatter",
    "bubble",
)


def _json_safe(val):
    if val is None or isinstance(val, (str, int, float, bool)):
        return val
    if isinstance(val, decimal.Decimal):
        return float(val)
    if isinstance(val, (datetime.datetime, datetime.date)):
        return val.isoformat()
    if hasattr(val, "read"):
        try:
            return val.read()
        except Exception:
            return str(val)
    return str(val)


def _find_support_dir() -> str:
    for path in (
        os.environ.get("SUPPORT_SITE_DIR", ""),
        os.path.join(SCRIPT_DIR, "support-site"),
        os.path.join(SCRIPT_DIR, "..", "sql", "support-site"),
    ):
        if path and os.path.isdir(path):
            return os.path.abspath(path)
    return ""


def _find_book_csv() -> str:
    for path in (
        os.environ.get("BOOK_CSV_PATH", ""),
        os.path.join(SCRIPT_DIR, "movie_from_book.csv"),
        os.path.join(SCRIPT_DIR, "..", "sql", "data", "movie_from_book", "movie_from_book.csv"),
    ):
        if path and os.path.isfile(path):
            return os.path.abspath(path)
    return ""


def _build_sample_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.executescript(SAMPLE_SCHEMA_DDL)

    cur.executemany(
        "INSERT INTO GENRE VALUES (?, ?)",
        [(1, "Drama"), (2, "Sci-Fi"), (3, "Crime"), (4, "Comedy"), (5, "Action")],
    )
    cur.executemany(
        "INSERT INTO MOVIES VALUES (?, ?, ?, ?, ?, ?)",
        [
            (101, "Forrest Gump", 1994, 1, "Academy Award Best Picture", "Paramount"),
            (102, "Saving Private Ryan", 1998, 5, "Academy Award Best Director", "Amblin Entertainment"),
            (103, "Cast Away", 2000, 1, "Academy Award Nominee", "20th Century Fox"),
            (104, "Dune", 2021, 2, "Academy Award Best Cinematography", "Legendary"),
            (105, "Ocean's Eleven", 2001, 3, "None", "Warner Bros"),
            (106, "Jurassic Park", 1993, 2, "Academy Award Best Visual Effects", "Amblin Entertainment"),
            (107, "The Grand Budapest Hotel", 2014, 4, "Academy Award Best Production Design", "Fox Searchlight"),
            (108, "House of Gucci", 2021, 3, "None", "MGM"),
        ],
    )
    cur.executemany(
        "INSERT INTO ACTORS VALUES (?, ?, ?)",
        [
            (1, 101, "Tom Hanks"),
            (2, 102, "Tom Hanks"),
            (3, 103, "Tom Hanks"),
            (4, 104, "Timothee Chalamet"),
            (5, 105, "George Clooney"),
            (6, 105, "Brad Pitt"),
            (7, 106, "Sam Neill"),
            (8, 107, "Ralph Fiennes"),
            (9, 108, "Lady Gaga"),
        ],
    )
    cur.executemany(
        "INSERT INTO CUSTOMER VALUES (?, ?, ?, ?, ?)",
        [
            (1, "Alice", "Chen", "United States", 34),
            (2, "Marco", "Rossi", "Italy", 41),
            (3, "Priya", "Patel", "United Kingdom", 29),
            (4, "Liam", "O'Connor", "Ireland", 37),
            (5, "Sofia", "Martinez", "Spain", 26),
        ],
    )
    cur.executemany(
        "INSERT INTO STREAMS VALUES (?, ?, ?, ?, ?, ?)",
        [
            (1, 1, 101, 1, "2026-01-05", 3.99),
            (2, 2, 101, 1, "2026-01-12", 3.99),
            (3, 3, 101, 1, "2026-02-01", 3.99),
            (4, 4, 101, 1, "2026-02-14", 3.99),
            (5, 1, 102, 5, "2026-01-20", 3.99),
            (6, 2, 102, 5, "2026-02-18", 3.99),
            (7, 5, 102, 5, "2026-03-02", 3.99),
            (8, 3, 103, 1, "2026-02-10", 2.99),
            (9, 4, 103, 1, "2026-03-08", 2.99),
            (10, 1, 104, 2, "2026-01-09", 4.99),
            (11, 2, 104, 2, "2026-01-15", 4.99),
            (12, 3, 104, 2, "2026-02-22", 4.99),
            (13, 4, 104, 2, "2026-03-01", 4.99),
            (14, 5, 104, 2, "2026-03-19", 4.99),
            (15, 2, 105, 3, "2026-02-05", 2.99),
            (16, 5, 105, 3, "2026-03-11", 2.99),
            (17, 1, 106, 2, "2026-02-28", 3.99),
            (18, 3, 106, 2, "2026-03-15", 3.99),
            (19, 4, 107, 4, "2026-03-21", 2.99),
            (20, 5, 108, 3, "2026-03-25", 3.99),
        ],
    )

    csv_path = _find_book_csv()
    if csv_path:
        with open(csv_path, newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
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
    else:
        cur.executemany("INSERT INTO MOVIE_FROM_BOOK VALUES (?, ?, ?, ?, ?)", FALLBACK_BOOKS)

    conn.commit()
    return conn


def _load_rag_chunks() -> list[dict]:
    support_dir = _find_support_dir()
    chunks = []
    if support_dir:
        for path in sorted(glob.glob(os.path.join(support_dir, "*.html"))):
            fname = os.path.basename(path)
            if fname == "index.html":
                continue
            raw = open(path, encoding="utf-8").read()
            pairs = re.findall(r"<h2[^>]*>(.*?)</h2>\s*<p[^>]*>(.*?)</p>", raw, flags=re.S | re.I)
            for title, body in pairs:
                clean_title = html.unescape(re.sub(r"<[^>]+>", "", title)).strip()
                clean_body = html.unescape(re.sub(r"<[^>]+>", "", body)).strip()
                chunks.append({"source": fname, "title": clean_title, "text": f"{clean_title}\n{clean_body}"})
    return chunks if chunks else list(FALLBACK_RAG_CHUNKS)


def _tokenize(text: str) -> list[str]:
    tokens = re.findall(r"[a-z0-9]+", text.lower())
    synonyms = {
        "hear": ["sound", "audio", "volume", "muted"],
        "lips": ["audio", "sync", "sound"],
        "quiet": ["sound", "volume", "muted"],
        "slow": ["buffers", "buffering", "bandwidth", "stutters"],
        "frozen": ["freezes", "playback"],
        "charge": ["billing", "payment", "invoice"],
        "login": ["password", "sign", "account"],
        "tv": ["device", "smart", "compatibility"],
    }
    out = list(tokens)
    for t in tokens:
        out.extend(synonyms.get(t, []))
    return out


def _strip_sql_fences(sql: str) -> str:
    sql = sql.strip()
    sql = re.sub(r"^```(?:sql)?\s*", "", sql, flags=re.I)
    sql = re.sub(r"\s*```$", "", sql)
    return sql.strip().rstrip(";").strip()


def _strip_think(text: str) -> str:
    if not isinstance(text, str):
        return ""
    cleaned = re.sub(r"<think>.*?</think>\s*", "", text, flags=re.DOTALL)
    if "</think>" in cleaned:
        cleaned = cleaned.split("</think>", 1)[1]
    return cleaned.lstrip()


def _is_readonly_select(sql: str) -> bool:
    s = sql.strip().upper()
    if not (s.startswith("SELECT") or s.startswith("WITH")):
        return False
    forbidden = r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|TRUNCATE|MERGE|CREATE|GRANT|REVOKE|EXEC|EXECUTE|BEGIN|CALL)\b"
    return not re.search(forbidden, s)


def _normalize_chart_type(raw: str) -> str:
    s = (raw or "").strip().lower().replace("_", "").replace("-", "").replace(" ", "")
    mapping = {
        "bar": "bar",
        "horizontalbar": "horizontalBar",
        "hbar": "horizontalBar",
        "line": "line",
        "area": "line",
        "pie": "pie",
        "donut": "doughnut",
        "doughnut": "doughnut",
        "radar": "radar",
        "spider": "radar",
        "polararea": "polarArea",
        "polar": "polarArea",
        "scatter": "scatter",
        "bubble": "bubble",
    }
    return mapping.get(s, "bar")


def _infer_chart(rows: list[dict], question: str, forced_type: str | None = None, forced_title: str | None = None) -> dict | None:
    if not rows or len(rows) < 2 or len(rows) > 40:
        return None
    keys = list(rows[0].keys())
    if len(keys) < 2:
        return None

    str_keys, num_keys = [], []
    for k in keys:
        vals = [r.get(k) for r in rows if r.get(k) is not None]
        if not vals:
            continue
        if all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in vals):
            num_keys.append(k)
        else:
            str_keys.append(k)

    if not num_keys:
        return None

    label_key = str_keys[0] if str_keys else keys[0]
    val_key = num_keys[0] if num_keys[0] != label_key else (num_keys[1] if len(num_keys) > 1 else num_keys[0])

    q_lower = (question or "").lower()
    if forced_type:
        chart_type = _normalize_chart_type(forced_type)
    elif "bubble" in q_lower:
        chart_type = "bubble"
    elif any(w in q_lower for w in ("scatter", "correlation", " vs ", "versus")):
        chart_type = "scatter"
    elif any(w in q_lower for w in ("radar", "spider")):
        chart_type = "radar"
    elif any(w in q_lower for w in ("polar", "radial")):
        chart_type = "polarArea"
    elif "horizontal" in q_lower:
        chart_type = "horizontalBar"
    elif any(w in q_lower for w in ("donut", "doughnut", "ring", "share", "proportion", "breakdown")):
        chart_type = "doughnut"
    elif "pie" in q_lower:
        chart_type = "pie"
    elif any(w in q_lower for w in ("line", "trend", "over time", "timeline", "by date", "by month", "by year")):
        chart_type = "line"
    elif re.search(r"date|day|month|year|time", label_key, flags=re.I):
        chart_type = "line"
    else:
        chart_type = "bar"

    labels = [str(r.get(label_key, "")) for r in rows]
    values = [round(float(r.get(val_key, 0) or 0), 2) for r in rows]

    x_key = num_keys[0] if len(num_keys) >= 2 else label_key
    y_key = num_keys[1] if len(num_keys) >= 2 else val_key
    r_key = num_keys[2] if len(num_keys) >= 3 else y_key
    x_values = [round(float(r.get(x_key, i + 1) or 0), 2) for i, r in enumerate(rows)] if len(num_keys) >= 2 else list(range(1, len(rows) + 1))
    y_values = [round(float(r.get(y_key, 0) or 0), 2) for r in rows]
    r_values = [round(float(r.get(r_key, 1) or 1), 2) for r in rows]

    title = forced_title or f"{val_key.replace('_', ' ').title()} by {label_key.replace('_', ' ').title()}"
    return {
        "type": chart_type,
        "supported_types": list(SUPPORTED_CHART_TYPES),
        "title": title,
        "label_key": label_key,
        "value_key": val_key,
        "labels": labels,
        "values": values,
        "x_key": x_key,
        "y_key": y_key,
        "r_key": r_key,
        "x_values": x_values,
        "y_values": y_values,
        "r_values": r_values,
    }


def _detect_gpu() -> dict:
    try:
        out = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=name,memory.used,memory.total,utilization.gpu", "--format=csv,noheader,nounits"],
            text=True,
            timeout=3,
        ).strip().splitlines()[0]
        parts = [p.strip() for p in out.split(",")]
        return {
            "name": parts[0],
            "vram_used_mb": int(parts[1]),
            "vram_total_mb": int(parts[2]),
            "utilization_pct": int(parts[3]),
        }
    except Exception:
        return {"name": "GPU", "vram_used_mb": 0, "vram_total_mb": 0, "utilization_pct": 0}


class ApexSelectAIBackend:
    def __init__(self, upstream_url: str, backend: str, model: str, api_key: str = "", thinking_mode: str = "off"):
        self.upstream_url = upstream_url.rstrip("/")
        self.backend = backend
        self.model = model
        self.api_key = api_key
        self.thinking_mode = thinking_mode
        self.lock = threading.Lock()
        self.sample_conn = _build_sample_db()
        self.rag_chunks = _load_rag_chunks()

        # Optional live Oracle Database connection
        self.oracle_conn = None
        self.oracle_info = None  # {"user": ..., "dsn": ..., "schema_ddl": ..., "tables": [...]}

        # Auto-connect to Oracle DB if env vars are provided at startup
        if os.environ.get("ORACLE_USER") and os.environ.get("ORACLE_PASSWORD") and os.environ.get("ORACLE_DSN"):
            try:
                self.connect_oracle(
                    user=os.environ["ORACLE_USER"],
                    password=os.environ["ORACLE_PASSWORD"],
                    dsn=os.environ["ORACLE_DSN"],
                    wallet_dir=os.environ.get("ORACLE_WALLET_DIR", ""),
                    wallet_password=os.environ.get("ORACLE_WALLET_PASSWORD", ""),
                    schema=os.environ.get("ORACLE_SCHEMA", ""),
                )
            except Exception as e:
                print(f"[oracle] Startup auto-connect skipped ({e})", flush=True)

    # ------------------------------------------------------------------
    # Real Oracle Database Connection (python-oracledb thin mode)
    # ------------------------------------------------------------------
    def _introspect_oracle_schema(self, conn, schema_owner: str) -> tuple[str, list[dict]]:
        cur = conn.cursor()
        owner = schema_owner.upper()
        cur.execute(
            """
            SELECT t.table_name, c.column_name, c.data_type, cc.comments
            FROM all_tables t
            JOIN all_tab_columns c
              ON t.owner = c.owner AND t.table_name = c.table_name
            LEFT JOIN all_col_comments cc
              ON c.owner = cc.owner AND c.table_name = cc.table_name AND c.column_name = cc.column_name
            WHERE t.owner = :owner
              AND t.table_name NOT LIKE 'BIN$%'
            ORDER BY t.table_name, c.column_id
            """,
            {"owner": owner},
        )
        by_table: dict[str, list[tuple]] = {}
        for tname, cname, dtype, comment in cur.fetchall():
            by_table.setdefault(tname, []).append((cname, dtype, comment))

        # Also include views in the schema
        cur.execute(
            """
            SELECT v.view_name, c.column_name, c.data_type, cc.comments
            FROM all_views v
            JOIN all_tab_columns c
              ON v.owner = c.owner AND v.view_name = c.table_name
            LEFT JOIN all_col_comments cc
              ON c.owner = cc.owner AND c.table_name = cc.table_name AND c.column_name = cc.column_name
            WHERE v.owner = :owner
            ORDER BY v.view_name, c.column_id
            """,
            {"owner": owner},
        )
        for vname, cname, dtype, comment in cur.fetchall():
            by_table.setdefault(vname, []).append((cname, dtype, comment))

        cur.close()

        ddl_lines = []
        tables_meta = []
        for tname in sorted(by_table.keys())[:40]:
            cols = by_table[tname]
            col_defs = []
            for cname, dtype, comment in cols:
                c_str = f'    "{cname}" {dtype}'
                if comment:
                    c_str += f" -- {str(comment).strip()[:100]}"
                col_defs.append(c_str)
            ddl_lines.append(f'CREATE TABLE "{owner}"."{tname}" (\n' + ",\n".join(col_defs) + "\n);")
            tables_meta.append({"name": tname, "owner": owner, "columns": [c[0] for c in cols]})

        return "\n\n".join(ddl_lines), tables_meta

    def connect_oracle(
        self,
        user: str,
        password: str,
        dsn: str,
        wallet_dir: str = "",
        wallet_password: str = "",
        schema: str = "",
    ) -> dict:
        try:
            import oracledb
        except ImportError:
            raise RuntimeError(
                "Python package 'oracledb' is not installed. Run: pip install oracledb"
            )

        user = (user or "").strip()
        dsn = (dsn or "").strip()
        if not user or not password or not dsn:
            raise ValueError("user, password, and dsn are required (e.g., host:1521/FREEPDB1).")

        kwargs = {"user": user, "password": password, "dsn": dsn}
        if wallet_dir and wallet_dir.strip():
            wdir = wallet_dir.strip()
            kwargs["config_dir"] = wdir
            kwargs["wallet_location"] = wdir
            if wallet_password:
                kwargs["wallet_password"] = wallet_password

        new_conn = oracledb.connect(**kwargs)
        owner = (schema or user).strip().upper()
        ddl, tables_meta = self._introspect_oracle_schema(new_conn, owner)

        with self.lock:
            if self.oracle_conn is not None:
                try:
                    self.oracle_conn.close()
                except Exception:
                    pass
            self.oracle_conn = new_conn
            self.oracle_info = {
                "user": user,
                "owner": owner,
                "dsn": dsn,
                "schema_ddl": ddl,
                "tables": tables_meta,
            }

        return {
            "connected": True,
            "db_type": "oracle",
            "user": user,
            "owner": owner,
            "dsn": dsn,
            "table_count": len(tables_meta),
            "tables": [t["name"] for t in tables_meta],
        }

    def disconnect_oracle(self) -> dict:
        with self.lock:
            if self.oracle_conn is not None:
                try:
                    self.oracle_conn.close()
                except Exception:
                    pass
            self.oracle_conn = None
            self.oracle_info = None
        return {"connected": False, "db_type": "sample_sqlite"}

    def _active_dialect_and_schema(self) -> tuple[str, str, list[str]]:
        if self.oracle_conn is not None and self.oracle_info is not None:
            return (
                "Oracle SQL (use FETCH FIRST N ROWS ONLY, never LIMIT)",
                self.oracle_info["schema_ddl"] or f"-- No tables found in schema {self.oracle_info['owner']}",
                [t["name"] for t in self.oracle_info["tables"]],
            )
        return ("SQLite SQL", SAMPLE_SCHEMA_DDL, list(SAMPLE_TABLES))

    def _run_select(self, sql: str, max_rows: int = 100) -> list[dict]:
        q = _strip_sql_fences(sql)
        if not _is_readonly_select(q):
            raise ValueError("Only read-only SELECT queries are permitted.")

        with self.lock:
            if self.oracle_conn is not None:
                cur = self.oracle_conn.cursor()
                try:
                    cur.execute(q)
                    cols = [d[0] for d in (cur.description or [])]
                    raw_rows = cur.fetchmany(max_rows)
                    return [{cols[i]: _json_safe(r[i]) for i in range(len(cols))} for r in raw_rows]
                finally:
                    cur.close()
            else:
                rows = self.sample_conn.execute(q).fetchmany(max_rows)
                return [{k: _json_safe(r[k]) for k in r.keys()} for r in rows]

    # ------------------------------------------------------------------
    # LLM & RAG Helpers
    # ------------------------------------------------------------------
    def _call_llm(self, messages: list[dict], tools: list[dict] | None = None, temperature: float = 0.1, max_tokens: int = 512) -> tuple[dict, float]:
        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": False,
        }
        if self.thinking_mode == "off":
            if self.backend == "ollama":
                payload["think"] = False
                payload["reasoning_effort"] = "none"
            elif self.backend == "vllm":
                payload["chat_template_kwargs"] = {"enable_thinking": False}
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"

        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.backend == "vllm" and self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        req = urllib.request.Request(
            f"{self.upstream_url}/v1/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        t0 = time.time()
        with urllib.request.urlopen(req, timeout=180) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        dt = time.time() - t0
        msg = data["choices"][0]["message"]
        if self.thinking_mode == "off" and isinstance(msg.get("content"), str):
            msg["content"] = _strip_think(msg["content"])
        return msg, dt

    def _retrieve_rag(self, query: str, top_k: int = 3) -> list[dict]:
        doc_tokens = [_tokenize(c["text"]) for c in self.rag_chunks]
        df = Counter()
        for toks in doc_tokens:
            for t in set(toks):
                df[t] += 1
        n_docs = max(len(self.rag_chunks), 1)

        def tfidf(toks):
            tf = Counter(toks)
            return {t: (1 + math.log(cnt)) * math.log((n_docs + 1) / (df.get(t, 0) + 1)) for t, cnt in tf.items()}

        q_vec = tfidf(_tokenize(query))
        q_norm = math.sqrt(sum(v * v for v in q_vec.values())) or 1.0

        scored = []
        for chunk, toks in zip(self.rag_chunks, doc_tokens):
            d_vec = tfidf(toks)
            d_norm = math.sqrt(sum(v * v for v in d_vec.values())) or 1.0
            dot = sum(q_vec[t] * d_vec.get(t, 0.0) for t in q_vec)
            score = round(dot / (q_norm * d_norm), 4)
            scored.append((score, chunk))

        scored.sort(key=lambda x: x[0], reverse=True)
        return [{**c, "score": s} for s, c in scored[:top_k]]

    # ------------------------------------------------------------------
    # Public API Handlers
    # ------------------------------------------------------------------
    def get_meta(self, host_header: str = "") -> dict:
        if self.oracle_conn is not None and self.oracle_info is not None:
            db_meta = {
                "db_type": "oracle",
                "label": f"Oracle DB ({self.oracle_info['owner']}@{self.oracle_info['dsn']})",
                "user": self.oracle_info["user"],
                "owner": self.oracle_info["owner"],
                "dsn": self.oracle_info["dsn"],
                "tables": self.oracle_info["tables"],
            }
        else:
            tables = []
            with self.lock:
                for tbl in SAMPLE_TABLES:
                    cnt = self.sample_conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
                    cols = [r[1] for r in self.sample_conn.execute(f"PRAGMA table_info({tbl})").fetchall()]
                    tables.append({"name": tbl, "rows": cnt, "columns": cols})
            db_meta = {
                "db_type": "sample_sqlite",
                "label": "Sample DB (MovieStream)",
                "tables": tables,
            }

        try:
            import oracledb  # noqa: F401
            oracledb_installed = True
        except ImportError:
            oracledb_installed = False

        return {
            "gpu": _detect_gpu(),
            "backend": self.backend,
            "model": self.model,
            "host": host_header,
            "auth_required": bool(self.api_key),
            "oracledb_installed": oracledb_installed,
            "database": db_meta,
            "rag_chunks": len(self.rag_chunks),
            "supported_charts": list(SUPPORTED_CHART_TYPES),
        }

    def get_table_preview(self, table_name: str) -> dict:
        tbl = re.sub(r"[^A-Za-z0-9_$#]", "", (table_name or "").upper())
        _, _, valid = self._active_dialect_and_schema()
        if tbl not in valid:
            raise ValueError(f"Unknown table: {table_name}")
        if self.oracle_conn is not None and self.oracle_info is not None:
            owner = self.oracle_info["owner"]
            rows = self._run_select(f'SELECT * FROM "{owner}"."{tbl}" FETCH FIRST 20 ROWS ONLY', max_rows=20)
        else:
            rows = self._run_select(f'SELECT * FROM "{tbl}" LIMIT 20', max_rows=20)
        return {"table": tbl, "rows": rows}

    def handle_chat(self, payload: dict) -> dict:
        mode = (payload.get("mode") or "sql").lower()
        if mode == "nl2sql":
            mode = "sql"
        prompt = (payload.get("prompt") or "").strip()
        history = payload.get("history") or []
        if not prompt:
            raise ValueError("Prompt is required.")

        t_start = time.time()
        dialect, schema_ddl, valid_tables = self._active_dialect_and_schema()
        is_oracle = self.oracle_conn is not None

        if mode == "chat":
            msgs = [{"role": "system", "content": "You are a concise, helpful SQL and Oracle Database assistant running on local Qwen3.5-9B."}]
            for h in history[-6:]:
                if isinstance(h, dict) and h.get("role") in ("user", "assistant") and h.get("content"):
                    msgs.append({"role": h["role"], "content": str(h["content"])[:2000]})
            msgs.append({"role": "user", "content": prompt})
            msg, _ = self._call_llm(msgs)
            return {
                "mode": "chat",
                "model": self.model,
                "answer": (msg.get("content") or "").strip(),
                "latency_s": round(time.time() - t_start, 2),
            }

        if mode == "rag":
            hits = self._retrieve_rag(prompt, top_k=3)
            context = "\n\n".join(f"[Source: {h['source']}]\n{h['text']}" for h in hits)
            msg, _ = self._call_llm(
                [
                    {"role": "system", "content": "Answer strictly using the retrieved documentation below and cite the source filename."},
                    {"role": "user", "content": f"Documentation:\n{context}\n\nQuestion: {prompt}"},
                ]
            )
            return {
                "mode": "rag",
                "model": self.model,
                "answer": (msg.get("content") or "").strip(),
                "sources": hits,
                "latency_s": round(time.time() - t_start, 2),
            }

        if mode == "sql":
            sql_prompt = (
                f"Generate a single read-only SELECT query in {dialect} using ONLY the tables and columns below. "
                "Return ONLY raw SQL with no markdown fences, no trailing semicolon, and no explanation.\n\n"
                f"{schema_ddl}\n\n"
                f"Question: {prompt}"
            )
            msg, _ = self._call_llm([{"role": "user", "content": sql_prompt}], temperature=0.0, max_tokens=256)
            sql = _strip_sql_fences(msg.get("content") or "")

            rows, sql_error = [], None
            try:
                rows = self._run_select(sql, max_rows=100)
            except Exception as e:
                sql_error = str(e)

            if sql_error:
                answer = f"SQL error: {sql_error}"
                chart = None
            else:
                nar_prompt = (
                    f"Question: {prompt}\nSQL: {sql}\nRows (JSON): {json.dumps(rows[:30])}\n"
                    "Write a concise 1-2 sentence answer strictly grounded in these rows."
                )
                nmsg, _ = self._call_llm([{"role": "user", "content": nar_prompt}], max_tokens=200)
                answer = (nmsg.get("content") or "").strip()
                chart = _infer_chart(rows, prompt)

            return {
                "mode": "sql",
                "model": self.model,
                "db_type": "oracle" if is_oracle else "sample_sqlite",
                "answer": answer,
                "sql": sql,
                "sql_error": sql_error,
                "rows": rows,
                "chart": chart,
                "latency_s": round(time.time() - t_start, 2),
            }

        if mode == "agent":
            tools = [
                {
                    "type": "function",
                    "function": {
                        "name": "distinct_values_check",
                        "description": "List distinct values of a column in a database table.",
                        "parameters": {
                            "type": "object",
                            "properties": {"table_name": {"type": "string"}, "column_name": {"type": "string"}},
                            "required": ["table_name", "column_name"],
                        },
                    },
                },
                {
                    "type": "function",
                    "function": {
                        "name": "range_values_check",
                        "description": "Get MIN and MAX values of a numeric or date column.",
                        "parameters": {
                            "type": "object",
                            "properties": {"table_name": {"type": "string"}, "column_name": {"type": "string"}},
                            "required": ["table_name", "column_name"],
                        },
                    },
                },
                {
                    "type": "function",
                    "function": {
                        "name": "execute_sql",
                        "description": f"Run a read-only {dialect} SELECT query and return JSON rows.",
                        "parameters": {
                            "type": "object",
                            "properties": {"query": {"type": "string"}},
                            "required": ["query"],
                        },
                    },
                },
                {
                    "type": "function",
                    "function": {
                        "name": "generate_chart",
                        "description": "Configure chart rendering for the latest execute_sql result.",
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "chart_type": {"type": "string", "enum": list(SUPPORTED_CHART_TYPES)},
                                "title": {"type": "string"},
                            },
                            "required": ["chart_type"],
                        },
                    },
                },
            ]

            messages = [
                {
                    "role": "system",
                    "content": (
                        f"You are a database analyst agent using {dialect}. Use the provided tools to inspect tables, "
                        "run SELECT queries, and optionally configure charts, then answer concisely.\n"
                        f"Schema:\n{schema_ddl}"
                    ),
                },
                {"role": "user", "content": prompt},
            ]

            tool_trace = []
            last_sql, last_rows = None, []
            chart_override_type, chart_override_title = None, None
            valid_set = set(valid_tables)

            for step in range(1, 6):
                msg, dt = self._call_llm(messages, tools=tools, temperature=0.0, max_tokens=384)
                tcalls = msg.get("tool_calls") or []
                if not tcalls:
                    return {
                        "mode": "agent",
                        "model": self.model,
                        "db_type": "oracle" if is_oracle else "sample_sqlite",
                        "answer": (msg.get("content") or "").strip(),
                        "sql": last_sql,
                        "rows": last_rows,
                        "chart": _infer_chart(last_rows, prompt, chart_override_type, chart_override_title) if last_rows else None,
                        "tool_trace": tool_trace,
                        "latency_s": round(time.time() - t_start, 2),
                    }

                messages.append(msg)
                for tc in tcalls:
                    fn = tc["function"]["name"]
                    raw_args = tc["function"].get("arguments", "{}")
                    args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                    try:
                        if fn in ("distinct_values_check", "range_values_check"):
                            tbl = re.sub(r"[^A-Za-z0-9_$#]", "", str(args["table_name"]).upper())
                            col = re.sub(r"[^A-Za-z0-9_$#]", "", str(args["column_name"]).upper())
                            if tbl not in valid_set:
                                result_obj = {"error": f"Unknown table {tbl}"}
                            else:
                                table_ref = f'"{self.oracle_info["owner"]}"."{tbl}"' if is_oracle else f'"{tbl}"'
                                if fn == "distinct_values_check":
                                    lim = "FETCH FIRST 50 ROWS ONLY" if is_oracle else "LIMIT 50"
                                    rows = self._run_select(f'SELECT DISTINCT "{col}" AS VAL FROM {table_ref} ORDER BY 1 {lim}')
                                    result_obj = {"table": tbl, "column": col, "distinct_values": [r["VAL"] for r in rows]}
                                else:
                                    rows = self._run_select(f'SELECT MIN("{col}") AS MIN_VAL, MAX("{col}") AS MAX_VAL FROM {table_ref}')
                                    r0 = rows[0] if rows else {}
                                    result_obj = {"table": tbl, "column": col, "min": r0.get("MIN_VAL"), "max": r0.get("MAX_VAL")}
                        elif fn == "execute_sql":
                            rows = self._run_select(str(args["query"]), max_rows=100)
                            last_sql = _strip_sql_fences(str(args["query"]))
                            last_rows = rows
                            result_obj = {"rows": rows}
                        elif fn == "generate_chart":
                            chart_override_type = _normalize_chart_type(str(args.get("chart_type", "bar")))
                            chart_override_title = args.get("title") or chart_override_title
                            result_obj = {"status": "chart_configured", "chart_type": chart_override_type}
                        else:
                            result_obj = {"error": f"Unknown tool {fn}"}
                    except Exception as e:
                        result_obj = {"error": str(e)}

                    tool_trace.append({"step": step, "tool": fn, "args": args, "result": result_obj, "latency_s": round(dt, 2)})
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.get("id", f"call_{step}"),
                            "name": fn,
                            "content": json.dumps(result_obj),
                        }
                    )

            return {
                "mode": "agent",
                "model": self.model,
                "db_type": "oracle" if is_oracle else "sample_sqlite",
                "answer": "Agent reached maximum tool steps.",
                "sql": last_sql,
                "rows": last_rows,
                "chart": _infer_chart(last_rows, prompt, chart_override_type, chart_override_title) if last_rows else None,
                "tool_trace": tool_trace,
                "latency_s": round(time.time() - t_start, 2),
            }

        raise ValueError(f"Unsupported mode: {mode}")
