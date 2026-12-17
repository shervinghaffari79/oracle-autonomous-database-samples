#!/usr/bin/env python3
"""
Backend engine for the Local Qwen3.5-9B Interactive Report & AI SQL System.

Supports:
  1. Live Real Oracle Database via `python-oracledb` thin mode (no Instant Client needed).
     Connect via env vars (ORACLE_USER, ORACLE_PASSWORD, ORACLE_DSN, optional ORACLE_WALLET_DIR)
     OR at runtime from the UI's "Connect DB" modal.
  2. External Real-World SQLite Database files (`.db` / `.sqlite`, e.g. Chinook, Northwind, Sakila)
     via env var SQLITE_DB_PATH or `POST /api/ui/db/connect_sqlite`.
  3. Three built-in real-world databases ready out-of-the-box:
     - `core_app_fa`: Persian/Bilingual Core ERP (`SYSTEM_PAGES`, `PRODUCTION_ORDERS`, `SYSTEM_USERS`)
     - `enterprise_erp`: Enterprise Commerce & HR (`ORDERS`, `EMPLOYEES`, `CUSTOMERS`, `DEPARTMENTS`)
     - `moviestream`: Oracle MovieStream sample (`GENRE`, `MOVIES`, `ACTORS`, `CUSTOMER`, `STREAMS`, `MOVIE_FROM_BOOK`)

Capabilities:
  - Interactive Report engine: live column-scoped Row Search, structured removable filter chips,
    column sorting, pagination, visible-column selection, SQL aggregation for all 9 chart types,
    extra-column detail labels, and AI-powered "Search with AI" (English & Persian).
  - Direct SQL, 4-tool ReAct Agent, and local support-site RAG chat endpoints.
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

SUPPORTED_FILTER_OPS = (
    "eq",
    "neq",
    "contains",
    "not_contains",
    "starts_with",
    "gt",
    "gte",
    "lt",
    "lte",
    "is_null",
    "is_not_null",
    "in",
)

SUPPORTED_AGGREGATIONS = ("count", "sum", "avg", "min", "max", "none")

# ---------------------------------------------------------------------------
# Built-in Real-World Database Definitions & Bilingual Column Metadata
# ---------------------------------------------------------------------------

CORE_APP_FA_DDL = """
CREATE TABLE SYSTEM_PAGES (
    PAGE_ID INTEGER PRIMARY KEY,
    ENGLISH_NAME TEXT NOT NULL, -- English / internal page name
    PERSIAN_NAME TEXT,          -- Persian display title (NULL/empty for system-only pages)
    PAGE_NUMBER INTEGER NOT NULL,
    STATUS TEXT NOT NULL,       -- فعال (Active) or غیرفعال (Inactive)
    MODULE TEXT NOT NULL,
    VISITS_COUNT INTEGER DEFAULT 0
);

CREATE TABLE PRODUCTION_ORDERS (
    ORDER_ID INTEGER PRIMARY KEY,
    ORDER_CODE TEXT NOT NULL,
    MACHINE_TYPE TEXT NOT NULL,    -- نوع ماشین
    WEAVE_TYPE TEXT NOT NULL,      -- نوع بافت
    CARPET_MATERIAL TEXT NOT NULL, -- جنس فرش
    FACTORY_UNIT TEXT NOT NULL,    -- واحد تولید
    STATUS TEXT NOT NULL,          -- فعال / تکمیل شده / متوقف
    QUANTITY_SQM REAL NOT NULL,    -- متراژ (مترمربع)
    TOTAL_AMOUNT REAL NOT NULL,    -- مبلغ کل
    ORDER_DATE TEXT NOT NULL
);

CREATE TABLE SYSTEM_USERS (
    USER_ID INTEGER PRIMARY KEY,
    USERNAME TEXT NOT NULL,
    FULL_NAME TEXT NOT NULL,
    ROLE_NAME TEXT NOT NULL,
    DEPARTMENT TEXT NOT NULL,
    STATUS TEXT NOT NULL,          -- فعال / غیرفعال
    LOGIN_COUNT INTEGER NOT NULL
);
""".strip()

ENTERPRISE_ERP_DDL = """
CREATE TABLE ORDERS (
    ORDER_ID INTEGER PRIMARY KEY,
    ORDER_DATE TEXT NOT NULL,
    COMPANY_NAME TEXT NOT NULL,
    COUNTRY TEXT NOT NULL,
    REGION TEXT NOT NULL,
    CATEGORY TEXT NOT NULL,
    PRODUCT_NAME TEXT NOT NULL,
    QUANTITY INTEGER NOT NULL,
    UNIT_PRICE REAL NOT NULL,
    TOTAL_SALES REAL NOT NULL,
    ORDER_STATUS TEXT NOT NULL
);

CREATE TABLE EMPLOYEES (
    EMP_ID INTEGER PRIMARY KEY,
    FULL_NAME TEXT NOT NULL,
    JOB_TITLE TEXT NOT NULL,
    DEPARTMENT TEXT NOT NULL,
    CITY TEXT NOT NULL,
    SALARY REAL NOT NULL,
    HIRE_YEAR INTEGER NOT NULL,
    PERFORMANCE_SCORE REAL NOT NULL,
    STATUS TEXT NOT NULL
);

CREATE TABLE CUSTOMERS (
    CUST_ID INTEGER PRIMARY KEY,
    COMPANY_NAME TEXT NOT NULL,
    COUNTRY TEXT NOT NULL,
    REGION TEXT NOT NULL,
    SEGMENT TEXT NOT NULL,
    CREDIT_LIMIT REAL NOT NULL,
    STATUS TEXT NOT NULL
);

CREATE TABLE DEPARTMENTS (
    DEPT_ID INTEGER PRIMARY KEY,
    DEPARTMENT TEXT NOT NULL,
    LOCATION TEXT NOT NULL,
    ANNUAL_BUDGET REAL NOT NULL,
    HEADCOUNT INTEGER NOT NULL
);
""".strip()

MOVIESTREAM_DDL = """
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

# Column display labels (English & Persian) for clean Interactive Report headers & pills
COLUMN_LABELS = {
    # Core App FA
    "PAGE_ID": ("ID", "شناسه"),
    "ENGLISH_NAME": ("English Name", "نام انگلیسی"),
    "PERSIAN_NAME": ("Persian Name", "نام فارسی"),
    "PAGE_NUMBER": ("Page Number", "شماره صفحه"),
    "STATUS": ("Status", "وضعیت"),
    "MODULE": ("Module", "ماژول"),
    "VISITS_COUNT": ("Visits", "تعداد بازدید"),
    "ORDER_ID": ("Order ID", "کد سفارش"),
    "ORDER_CODE": ("Order Code", "شماره سفارش"),
    "MACHINE_TYPE": ("Machine Type", "نوع ماشین"),
    "WEAVE_TYPE": ("Weave Type", "نوع بافت"),
    "CARPET_MATERIAL": ("Carpet Material", "جنس فرش"),
    "FACTORY_UNIT": ("Factory Unit", "واحد تولید"),
    "QUANTITY_SQM": ("Area (sqm)", "متراژ"),
    "TOTAL_AMOUNT": ("Total Amount", "مبلغ کل"),
    "ORDER_DATE": ("Order Date", "تاریخ سفارش"),
    "USER_ID": ("User ID", "کد کاربر"),
    "USERNAME": ("Username", "نام کاربری"),
    "FULL_NAME": ("Full Name", "نام کامل"),
    "ROLE_NAME": ("Role", "نقش کاربری"),
    "DEPARTMENT": ("Department", "واحد سازمانی"),
    "LOGIN_COUNT": ("Logins", "تعداد ورود"),
    # Enterprise ERP
    "COMPANY_NAME": ("Company", "شرکت"),
    "COUNTRY": ("Country", "کشور"),
    "REGION": ("Region", "منطقه"),
    "CATEGORY": ("Category", "دسته‌بندی"),
    "PRODUCT_NAME": ("Product", "محصول"),
    "QUANTITY": ("Qty", "تعداد"),
    "UNIT_PRICE": ("Unit Price", "قیمت واحد"),
    "TOTAL_SALES": ("Total Sales", "فروش کل"),
    "ORDER_STATUS": ("Order Status", "وضعیت سفارش"),
    "EMP_ID": ("Emp ID", "کد پرسنلی"),
    "JOB_TITLE": ("Job Title", "سمت شغلی"),
    "CITY": ("City", "شهر"),
    "SALARY": ("Salary", "حقوق"),
    "HIRE_YEAR": ("Hire Year", "سال استخدام"),
    "PERFORMANCE_SCORE": ("Score", "امتیاز عملکرد"),
    "CUST_ID": ("Customer ID", "کد مشتری"),
    "SEGMENT": ("Segment", "بخش بازار"),
    "CREDIT_LIMIT": ("Credit Limit", "سقف اعتبار"),
    "DEPT_ID": ("Dept ID", "کد واحد"),
    "LOCATION": ("Location", "موقعیت"),
    "ANNUAL_BUDGET": ("Budget", "بودجه سالانه"),
    "HEADCOUNT": ("Headcount", "تعداد پرسنل"),
}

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

BUILTIN_DBS = {
    "core_app_fa": {
        "label_en": "Core ERP System (Persian & Bilingual)",
        "label_fa": "سامانه جامع تولید و مدیریت (Core ERP)",
        "default_table": "SYSTEM_PAGES",
        "default_lang": "fa",
    },
    "enterprise_erp": {
        "label_en": "Enterprise Commerce & HR (Orders, Employees, Customers)",
        "label_fa": "سامانه فروش و منابع انسانی (Enterprise ERP)",
        "default_table": "ORDERS",
        "default_lang": "en",
    },
    "moviestream": {
        "label_en": "Oracle MovieStream Sample DB",
        "label_fa": "دیتابیس نمونه MovieStream",
        "default_table": "MOVIES",
        "default_lang": "en",
    },
}


def _json_safe(val):
    if val is None or isinstance(val, (str, int, float, bool)):
        return val
    if isinstance(val, decimal.Decimal):
        return float(val)
    if isinstance(val, (datetime.datetime, datetime.date)):
        return val.isoformat()
    if isinstance(val, bytes):
        return val.decode("utf-8", errors="replace")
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


def _build_core_app_fa_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.executescript(CORE_APP_FA_DDL)

    # 20 rows: exactly 12 فعال (Active), 8 غیرفعال (Inactive), and 11 rows with non-empty PERSIAN_NAME
    cur.executemany(
        "INSERT INTO SYSTEM_PAGES VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            (1, "System Pages", None, 11, "فعال", "Core", 420),
            (2, "مدیریت کاربران", "مدیریت کاربران", 1000, "فعال", "Security", 1380),
            (3, "ادمین بازرسی محصول و ماشین", "ادمین بازرسی محصول و ماشین", 1004, "فعال", "Quality", 940),
            (4, "ادمین ردیابی", "ادمین ردیابی", 1002, "فعال", "Tracking", 865),
            (5, "Home", "صفحه اصلی", 1, "فعال", "Core", 5420),
            (6, "نقش کاربر", None, 7, "فعال", "Security", 310),
            (7, "System Pages List", None, 10, "فعال", "Core", 290),
            (8, "System Roles", None, 18, "فعال", "Security", 245),
            (9, "Notifications List", None, 24, "فعال", "Core", 615),
            (10, "نوع ماشین", "نوع ماشین", 46, "فعال", "Production", 780),
            (11, "نوع بافت", "نوع بافت", 42, "فعال", "Production", 720),
            (12, "جنس فرش", "جنس فرش", 58, "فعال", "Production", 690),
            (13, "ادمین بافندگی", "ادمین بافندگی", 1005, "غیرفعال", "Production", 180),
            (14, "ادمین سامانه", "ادمین سامانه", 1001, "غیرفعال", "Core", 210),
            (15, "ادمین سفارشات", "ادمین سفارشات", 1003, "غیرفعال", "Orders", 340),
            (16, "دستگاه بافندگی", "دستگاه بافندگی", 48, "غیرفعال", "Production", 195),
            (17, "Audit Logs", None, 90, "غیرفعال", "Security", 120),
            (18, "API Tokens", None, 92, "غیرفعال", "Security", 95),
            (19, "Batch Scheduler", None, 95, "غیرفعال", "Core", 150),
            (20, "Archive Reports", None, 99, "غیرفعال", "Reports", 88),
        ],
    )

    cur.executemany(
        "INSERT INTO PRODUCTION_ORDERS VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (101, "ORD-1404-001", "شونهر ۱۲۰۰ شانه", "تراکم ۳۶۰۰", "اکریلیک هیت‌ست", "سالن الف", "فعال", 480.0, 28800.0, "2026-01-12"),
            (102, "ORD-1404-002", "وندویل ۱۵۰۰ شانه", "تراکم ۴۵۰۰", "اکریلیک هیت‌ست", "سالن ب", "تکمیل شده", 620.0, 46500.0, "2026-01-18"),
            (103, "ORD-1404-003", "HCP X2 ۷۰۰ شانه", "تراکم ۲۵۵۰", "پلی‌استر", "سالن الف", "فعال", 950.0, 38000.0, "2026-01-25"),
            (104, "ORD-1404-004", "شونهر ۱۲۰۰ شانه", "تراکم ۳۶۰۰", "ابریشم مصنوعی", "سالن ج", "تکمیل شده", 310.0, 27900.0, "2026-02-02"),
            (105, "ORD-1404-005", "وندویل ۱۵۰۰ شانه", "تراکم ۴۵۰۰", "اکریلیک هیت‌ست", "سالن ب", "فعال", 540.0, 40500.0, "2026-02-09"),
            (106, "ORD-1404-006", "HCP X2 ۷۰۰ شانه", "تراکم ۲۵۵۰", "پلی‌پروپیلن", "سالن د", "متوقف", 410.0, 14350.0, "2026-02-14"),
            (107, "ORD-1404-007", "شونهر ۱۲۰۰ شانه", "تراکم ۳۶۰۰", "پشم طبیعی", "سالن ج", "فعال", 260.0, 29900.0, "2026-02-21"),
            (108, "ORD-1404-008", "وندویل ۱۰۰۰ شانه", "تراکم ۳۰۰۰", "اکریلیک هیت‌ست", "سالن الف", "تکمیل شده", 720.0, 39600.0, "2026-03-01"),
            (109, "ORD-1404-009", "وندویل ۱۵۰۰ شانه", "تراکم ۴۵۰۰", "ابریشم مصنوعی", "سالن ب", "فعال", 390.0, 37050.0, "2026-03-08"),
            (110, "ORD-1404-010", "HCP X2 ۷۰۰ شانه", "تراکم ۲۵۵۰", "پلی‌استر", "سالن د", "تکمیل شده", 840.0, 33600.0, "2026-03-14"),
            (111, "ORD-1404-011", "وندویل ۱۰۰۰ شانه", "تراکم ۳۰۰۰", "پشم طبیعی", "سالن ج", "فعال", 330.0, 34650.0, "2026-03-20"),
            (112, "ORD-1404-012", "شونهر ۱۲۰۰ شانه", "تراکم ۳۶۰۰", "اکریلیک هیت‌ست", "سالن الف", "متوقف", 290.0, 17400.0, "2026-03-27"),
            (113, "ORD-1404-013", "وندویل ۱۵۰۰ شانه", "تراکم ۴۵۰۰", "اکریلیک هیت‌ست", "سالن ب", "تکمیل شده", 680.0, 51000.0, "2026-04-04"),
            (114, "ORD-1404-014", "وندویل ۱۰۰۰ شانه", "تراکم ۳۰۰۰", "پلی‌استر", "سالن الف", "فعال", 590.0, 26550.0, "2026-04-11"),
            (115, "ORD-1404-015", "شونهر ۱۲۰۰ شانه", "تراکم ۳۶۰۰", "ابریشم مصنوعی", "سالن ج", "تکمیل شده", 450.0, 40500.0, "2026-04-18"),
        ],
    )

    cur.executemany(
        "INSERT INTO SYSTEM_USERS VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            (1, "admin", "علی محمدی", "مدیر سیستم", "فناوری اطلاعات", "فعال", 342),
            (2, "s.karimi", "سارا کریمی", "کارشناس کنترل کیفیت", "بازرسی محصول", "فعال", 218),
            (3, "r.hosseini", "رضا حسینی", "سرپرست تولید", "بافندگی", "فعال", 285),
            (4, "m.ahmadi", "مریم احمدی", "مدیر سفارشات", "فروش و سفارشات", "فعال", 194),
            (5, "h.moradi", "حسین مرادی", "اپراتور ماشین", "بافندگی", "فعال", 162),
            (6, "n.rezaei", "نگار رضایی", "تحلیل‌گر داده", "فناوری اطلاعات", "فعال", 240),
            (7, "a.rahimi", "امیر رحیمی", "بازرس فنی", "بازرسی محصول", "غیرفعال", 45),
            (8, "f.jafari", "فاطمه جعفری", "حسابدار ارشد", "مالی", "فعال", 177),
            (9, "k.noori", "کاوه نوری", "اپراتور ردیابی", "انبار و ردیابی", "فعال", 154),
            (10, "p.sadeghi", "پویا صادقی", "کارشناس فروش", "فروش و سفارشات", "غیرفعال", 62),
            (11, "e.kazemi", "الهام کاظمی", "مدیر کیفیت", "بازرسی محصول", "فعال", 205),
            (12, "b.tehrani", "بهرام تهرانی", "پشتیبان سامانه", "فناوری اطلاعات", "غیرفعال", 31),
        ],
    )
    conn.commit()
    return conn


def _build_enterprise_erp_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.executescript(ENTERPRISE_ERP_DDL)

    cur.executemany(
        "INSERT INTO DEPARTMENTS VALUES (?, ?, ?, ?, ?)",
        [
            (10, "Engineering", "San Francisco", 4200000, 18),
            (20, "Sales", "New York", 2800000, 14),
            (30, "Operations", "Frankfurt", 2100000, 12),
            (40, "Finance", "London", 1650000, 8),
            (50, "Customer Support", "Dubai", 1300000, 10),
        ],
    )

    cur.executemany(
        "INSERT INTO EMPLOYEES VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (1001, "Elena Vance", "Principal Architect", "Engineering", "San Francisco", 195000, 2020, 4.9, "Active"),
            (1002, "Marcus Chen", "Senior Database Engineer", "Engineering", "San Francisco", 168000, 2021, 4.7, "Active"),
            (1003, "Darius Rahimi", "ML Systems Engineer", "Engineering", "San Francisco", 174000, 2022, 4.8, "Active"),
            (1004, "Hannah Weber", "Cloud DevOps Lead", "Engineering", "Frankfurt", 152000, 2021, 4.6, "Active"),
            (1005, "Sophia Martinez", "VP of Sales", "Sales", "New York", 188000, 2019, 4.9, "Active"),
            (1006, "Daniel Brooks", "Enterprise Account Exec", "Sales", "New York", 142000, 2022, 4.4, "Active"),
            (1007, "Amir Farhadi", "Regional Sales Manager", "Sales", "Dubai", 136000, 2023, 4.6, "Active"),
            (1008, "Claire Moreau", "Account Executive", "Sales", "Paris", 118000, 2024, 4.1, "Inactive"),
            (1009, "Lukas Schneider", "Supply Chain Director", "Operations", "Frankfurt", 158000, 2020, 4.5, "Active"),
            (1010, "Kenji Sato", "Logistics Analyst", "Operations", "Tokyo", 112000, 2023, 4.3, "Active"),
            (1011, "Priya Nair", "Operations Specialist", "Operations", "Dubai", 98000, 2024, 4.2, "Active"),
            (1012, "Oliver Bennett", "Finance Controller", "Finance", "London", 149000, 2020, 4.7, "Active"),
            (1013, "Nadia Al-Mansoor", "FP&A Manager", "Finance", "Dubai", 128000, 2022, 4.5, "Active"),
            (1014, "Rachel Kim", "Senior Accountant", "Finance", "London", 106000, 2023, 4.0, "Inactive"),
            (1015, "Tariq Hassan", "Support Lead", "Customer Support", "Dubai", 104000, 2021, 4.8, "Active"),
            (1016, "Emma Lindqvist", "Technical Support Eng", "Customer Support", "London", 92000, 2023, 4.4, "Active"),
            (1017, "Mateo Silva", "Customer Success Mgr", "Customer Support", "New York", 108000, 2022, 4.6, "Active"),
            (1018, "Yuki Tanaka", "Data Platform Engineer", "Engineering", "Tokyo", 159000, 2022, 4.7, "Active"),
        ],
    )

    cur.executemany(
        "INSERT INTO CUSTOMERS VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            (201, "Apex Cloud Corp", "United States", "North America", "Enterprise", 500000, "Active"),
            (202, "RheinMetall Digital", "Germany", "EMEA", "Enterprise", 420000, "Active"),
            (203, "Gulf Logistics Group", "UAE", "EMEA", "Enterprise", 380000, "Active"),
            (204, "Nippon Robotics KK", "Japan", "APAC", "Enterprise", 450000, "Active"),
            (205, "Thames FinTech Ltd", "United Kingdom", "EMEA", "Mid-Market", 240000, "Active"),
            (206, "Parsian Textile Co", "Iran", "EMEA", "Mid-Market", 210000, "Active"),
            (207, "Nordic Retail AB", "Sweden", "EMEA", "Mid-Market", 190000, "Inactive"),
            (208, "Pacific BioLabs", "United States", "North America", "Enterprise", 480000, "Active"),
            (209, "Lumiere Media SAS", "France", "EMEA", "SMB", 95000, "Active"),
            (210, "Maple Energy Inc", "Canada", "North America", "Mid-Market", 260000, "Active"),
        ],
    )

    cur.executemany(
        "INSERT INTO ORDERS VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (5001, "2026-01-06", "Apex Cloud Corp", "United States", "North America", "AI Infrastructure", "GPU Inference Cluster", 4, 24500, 98000, "Completed"),
            (5002, "2026-01-11", "RheinMetall Digital", "Germany", "EMEA", "Database Software", "Autonomous DB License", 6, 12000, 72000, "Completed"),
            (5003, "2026-01-19", "Gulf Logistics Group", "UAE", "EMEA", "Analytics", "BI Suite Enterprise", 10, 4800, 48000, "Completed"),
            (5004, "2026-01-27", "Nippon Robotics KK", "Japan", "APAC", "AI Infrastructure", "Edge Tensor Node", 8, 9500, 76000, "Completed"),
            (5005, "2026-02-03", "Thames FinTech Ltd", "United Kingdom", "EMEA", "Security", "Zero-Trust Vault", 5, 7200, 36000, "Completed"),
            (5006, "2026-02-10", "Parsian Textile Co", "Iran", "EMEA", "ERP Modules", "Factory MES Connector", 3, 11500, 34500, "Shipped"),
            (5007, "2026-02-15", "Pacific BioLabs", "United States", "North America", "AI Infrastructure", "GPU Inference Cluster", 3, 24500, 73500, "Completed"),
            (5008, "2026-02-22", "Maple Energy Inc", "Canada", "North America", "Database Software", "Autonomous DB License", 4, 12000, 48000, "Completed"),
            (5009, "2026-03-01", "Lumiere Media SAS", "France", "EMEA", "Analytics", "BI Suite Standard", 8, 2400, 19200, "Cancelled"),
            (5010, "2026-03-05", "Apex Cloud Corp", "United States", "North America", "Security", "Zero-Trust Vault", 9, 7200, 64800, "Completed"),
            (5011, "2026-03-12", "Gulf Logistics Group", "UAE", "EMEA", "ERP Modules", "Fleet Tracking Suite", 5, 8900, 44500, "Shipped"),
            (5012, "2026-03-18", "RheinMetall Digital", "Germany", "EMEA", "AI Infrastructure", "Edge Tensor Node", 6, 9500, 57000, "Completed"),
            (5013, "2026-03-24", "Nippon Robotics KK", "Japan", "APAC", "Database Software", "Autonomous DB License", 5, 12000, 60000, "Pending"),
            (5014, "2026-04-02", "Thames FinTech Ltd", "United Kingdom", "EMEA", "Analytics", "BI Suite Enterprise", 7, 4800, 33600, "Completed"),
            (5015, "2026-04-09", "Parsian Textile Co", "Iran", "EMEA", "AI Infrastructure", "Local LLM Appliance", 2, 18500, 37000, "Completed"),
            (5016, "2026-04-14", "Pacific BioLabs", "United States", "North America", "Security", "Compliance Auditor", 6, 6100, 36600, "Shipped"),
            (5017, "2026-04-21", "Nordic Retail AB", "Sweden", "EMEA", "ERP Modules", "Inventory Sync Pack", 4, 5400, 21600, "Pending"),
            (5018, "2026-04-28", "Maple Energy Inc", "Canada", "North America", "Analytics", "Real-Time Telemetry", 6, 6500, 39000, "Completed"),
        ],
    )
    conn.commit()
    return conn


def _build_moviestream_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.executescript(MOVIESTREAM_DDL)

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
    tokens = re.findall(r"[a-z0-9\u0600-\u06FF]+", text.lower())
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
    sql = (sql or "").strip()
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


def _repair_json_text(raw: str) -> str:
    """Best-effort deterministic repair for common LLM JSON syntax slips."""
    s = (raw or "").strip()
    if not s:
        return s

    # 1. Remove trailing commas before } or ]
    s = re.sub(r",\s*([}\]])", r"\1", s)

    # 2. Insert missing commas between adjacent JSON members/elements separated by newline
    s = re.sub(r'([}\]"0-9]|true|false|null)[ \t]*\r?\n([ \t]*["{\[])', r'\1,\n\2', s)
    # Also fix adjacent objects/arrays without a comma on the same line: }{ or ][
    s = re.sub(r"(\})\s*(\{)", r"\1, \2", s)
    s = re.sub(r"(\])\s*(\[)", r"\1, \2", s)

    # 3. Walk string to escape raw control chars & obvious interior double-quotes,
    #    and track open containers so truncated JSON can be cleanly closed.
    out = []
    stack = []
    in_str = False
    escaped = False
    n = len(s)
    i = 0
    while i < n:
        ch = s[i]
        if in_str:
            if escaped:
                out.append(ch)
                escaped = False
            elif ch == "\\":
                out.append(ch)
                escaped = True
            elif ch == "\n":
                out.append("\\n")
            elif ch == "\r":
                out.append("\\r")
            elif ch == "\t":
                out.append("\\t")
            elif ch == '"':
                # Look ahead past spaces/tabs to see if this quote closes the string
                j = i + 1
                while j < n and s[j] in " \t\r\n":
                    j += 1
                nxt = s[j] if j < n else ""
                if nxt in ("", ",", "}", "]", ":"):
                    in_str = False
                    out.append(ch)
                else:
                    # Unescaped interior quote inside a string literal
                    out.append('\\"')
            else:
                out.append(ch)
        else:
            if ch == '"':
                in_str = True
                out.append(ch)
            elif ch in "{[":
                stack.append("}" if ch == "{" else "]")
                out.append(ch)
            elif ch in "}]":
                if stack and stack[-1] == ch:
                    stack.pop()
                out.append(ch)
            else:
                out.append(ch)
        i += 1

    if in_str:
        out.append('"')
    repaired = "".join(out).rstrip()
    # Trim any dangling partial comma or colon before auto-closing
    repaired = re.sub(r"[,:]\s*$", "", repaired)
    while stack:
        repaired += stack.pop()
    # Final trailing-comma cleanup after auto-close
    repaired = re.sub(r",\s*([}\]])", r"\1", repaired)
    return repaired


def _extract_json_object(text: str) -> dict:
    s = _strip_think(text or "").strip()
    s = re.sub(r"^```(?:json)?\s*", "", s, flags=re.I)
    s = re.sub(r"\s*```$", "", s).strip()
    candidates = [s]
    start = s.find("{")
    end = s.rfind("}")
    if start != -1 and end > start:
        candidates.append(s[start : end + 1])
    elif start != -1:
        candidates.append(s[start:])

    last_err = None
    for cand in candidates:
        if not cand:
            continue
        try:
            obj = json.loads(cand)
            if isinstance(obj, dict):
                return obj
        except Exception as e:
            last_err = e
        try:
            fixed = _repair_json_text(cand)
            obj = json.loads(fixed)
            if isinstance(obj, dict):
                return obj
        except Exception as e:
            last_err = e

    # Fallback: try raw_decode from the first '{' (handles trailing prose after valid JSON)
    if start != -1:
        for base in (s[start:], _repair_json_text(s[start:])):
            try:
                obj, _ = json.JSONDecoder().raw_decode(base)
                if isinstance(obj, dict):
                    return obj
            except Exception as e:
                last_err = e

    raise ValueError(f"LLM did not return a valid JSON object ({last_err}).")


def _is_readonly_select(sql: str) -> bool:
    s = (sql or "").strip().upper()
    if not (s.startswith("SELECT") or s.startswith("WITH")):
        return False
    forbidden = r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|TRUNCATE|MERGE|CREATE|GRANT|REVOKE|EXEC|EXECUTE|BEGIN|CALL|PRAGMA|ATTACH|DETACH)\b"
    return not re.search(forbidden, s)


def _is_numeric_type(dtype: str) -> bool:
    u = (dtype or "").upper()
    return any(k in u for k in ("INT", "NUM", "DEC", "REAL", "FLOAT", "DOUBLE", "BINARY_FLOAT", "BINARY_DOUBLE"))


def _col_labels(col_name: str, comment: str | None = None) -> tuple[str, str]:
    up = col_name.upper()
    if up in COLUMN_LABELS:
        return COLUMN_LABELS[up]
    pretty = col_name.replace("_", " ").title()
    if comment and len(comment.strip()) <= 36:
        c = comment.strip()
        if re.search(r"[\u0600-\u06FF]", c):
            return pretty, c
    return pretty, pretty


def _normalize_chart_type(raw: str) -> str:
    s = (
        (raw or "")
        .strip()
        .lower()
        .replace("\u064a", "\u06cc")
        .replace("\u0643", "\u06a9")
        .replace("\u200c", "")
        .replace("_", "")
        .replace("-", "")
        .replace(" ", "")
    )
    mapping = {
        "bar": "bar",
        "column": "bar",
        "verticalbar": "bar",
        "میله": "bar",
        "میلهای": "bar",
        "horizontalbar": "horizontalBar",
        "hbar": "horizontalBar",
        "افقی": "horizontalBar",
        "line": "line",
        "area": "line",
        "خطی": "line",
        "pie": "pie",
        "دایرهای": "pie",
        "دایره": "pie",
        "donut": "doughnut",
        "doughnut": "doughnut",
        "دونات": "doughnut",
        "radar": "radar",
        "spider": "radar",
        "رادار": "radar",
        "polararea": "polarArea",
        "polar": "polarArea",
        "قطبی": "polarArea",
        "scatter": "scatter",
        "پراکندگی": "scatter",
        "bubble": "bubble",
        "حبابی": "bubble",
    }
    return mapping.get(s, "bar")


def _has_persian(text: str) -> bool:
    return bool(re.search(r"[\u0600-\u06FF]", text or ""))


CHART_TYPE_LABELS_FA = {
    "pie": "نمودار دایره‌ای",
    "bar": "نمودار میله‌ای",
    "horizontalBar": "نمودار میله‌ای افقی",
    "line": "نمودار خطی",
    "doughnut": "نمودار دونات",
    "polarArea": "نمودار قطبی",
    "radar": "نمودار راداری",
    "scatter": "نمودار پراکندگی",
    "bubble": "نمودار حبابی",
}

CHART_TYPE_LABELS_EN = {
    "pie": "pie chart",
    "bar": "bar chart",
    "horizontalBar": "horizontal bar chart",
    "line": "line chart",
    "doughnut": "doughnut chart",
    "polarArea": "polar area chart",
    "radar": "radar chart",
    "scatter": "scatter chart",
    "bubble": "bubble chart",
}

_GENERIC_COL_TOKENS = {
    "id", "code", "name", "type", "num", "number", "no", "key", "ref",
    "order", "orders", "page", "pages", "user", "users", "system",
    "production", "carpet", "total", "count", "sum", "avg", "min", "max",
    "all", "row", "rows", "item", "items", "list", "chart", "report",
    "value", "data", "info", "table", "show", "display",
    "نام", "نوع", "شماره", "کد", "شناسه", "تعداد", "مجموع", "میانگین",
    "کل", "سفارش", "سفارشات", "سفارشها", "تولید", "فرش", "صفحه", "صفحات",
    "کاربر", "کاربران", "سیستم", "سامانه", "گزارش", "نمودار", "ردیف",
    "ردیفها", "فیلتر", "مقدار", "نمایش", "لیست", "جدول",
}


def _norm_text(text: str) -> str:
    if not text:
        return ""
    out = str(text).lower()
    out = out.replace("\u064a", "\u06cc").replace("\u0643", "\u06a9")
    out = out.replace("\u200c", " ")
    out = re.sub(r"[\u064b-\u065f\u0670]", "", out)
    out = re.sub(r"\s+", " ", out).strip()
    return out


def _is_identifier_column(col_meta: dict) -> bool:
    name = (col_meta.get("name") or "").upper()
    if name in (
        "ID", "UUID", "GUID", "USERNAME", "USER_NAME", "EMAIL",
        "PHONE", "MOBILE", "SSN", "NATIONAL_CODE", "CODE", "REF", "REFERENCE",
    ):
        return True
    if name.endswith(
        ("_ID", "_CODE", "_NO", "_NUM", "_NUMBER", "_KEY", "_UUID", "_GUID", "_SERIAL", "_SKU", "_REF")
    ):
        return True
    lfa = _norm_text(col_meta.get("label_fa") or "")
    if lfa.startswith(("کد ", "شماره ", "شناسه ")) or lfa in ("شناسه", "نام کاربری", "کد", "شماره"):
        return True
    len_ = _norm_text(col_meta.get("label_en") or "")
    if len_.endswith((" id", " code", " number", " no", " key", " sku")) or len_ in ("id", "code", "username"):
        return True
    return False


def _is_date_column(col_meta: dict) -> bool:
    dtype = (col_meta.get("type") or "").upper()
    if "DATE" in dtype or "TIME" in dtype:
        return True
    name = (col_meta.get("name") or "").upper()
    if name in ("DATE", "CREATED", "UPDATED") or name.endswith(("_DATE", "_AT", "_TIME", "_TIMESTAMP", "_DT")):
        return True
    lfa = _norm_text(col_meta.get("label_fa") or "")
    return "تاریخ" in lfa


def _prompt_mentions_column(prompt: str, col_meta: dict) -> bool:
    np = _norm_text(prompt)
    if not np or not col_meta:
        return False
    np_compact = np.replace(" ", "")

    def _matches_phrase(phrase: str) -> bool:
        ph = _norm_text(phrase)
        if not ph or len(ph) < 2:
            return False
        if ph.isascii():
            return bool(re.search(rf"(?<![a-z0-9_]){re.escape(ph)}(?![a-z0-9_])", np))
        if ph in np:
            return True
        if " " in ph and len(ph) >= 4 and ph.replace(" ", "") in np_compact:
            return True
        return False

    cname = (col_meta.get("name") or "").strip().lower()
    len_raw = (col_meta.get("label_en") or "").strip()
    lfa_raw = (col_meta.get("label_fa") or "").strip()

    exact_phrases = [
        cname,
        cname.replace("_", " "),
        len_raw,
        re.sub(r"\s*\([^)]*\)", "", len_raw).strip(),
        lfa_raw,
        re.sub(r"\s*\([^)]*\)", "", lfa_raw).strip(),
    ]
    if any(_matches_phrase(ph) for ph in exact_phrases if ph):
        return True

    # Identifier columns (ORDER_CODE, ORDER_ID, PAGE_ID, etc.) must be named explicitly
    # by full phrase so generic nouns like "سفارش" ("orders") never falsely match "شماره سفارش".
    if _is_identifier_column(col_meta):
        return False

    # For non-identifier multi-word labels, also allow matching distinctive single tokens
    # (e.g. "ماشین" -> MACHINE_TYPE, "بافت" -> WEAVE_TYPE, "جنس" -> CARPET_MATERIAL, "واحد" -> FACTORY_UNIT)
    for raw in (len_raw, lfa_raw):
        cleaned = _norm_text(re.sub(r"\s*\([^)]*\)", "", raw))
        parts = cleaned.split()
        if len(parts) < 2:
            continue
        for tok in parts:
            if len(tok) < 3 or tok in _GENERIC_COL_TOKENS:
                continue
            if tok.isascii():
                if re.search(rf"(?<![a-z0-9_]){re.escape(tok)}(?![a-z0-9_])", np):
                    return True
            else:
                if re.search(rf"(?<![\u0600-\u06FFa-z0-9_]){re.escape(tok)}", np):
                    return True
    return False


def _format_metric_label(agg: str, val_meta: dict | None, lang: str = "en") -> str:
    a = (agg or "count").lower()
    if a == "count" or not val_meta:
        return "تعداد" if lang == "fa" else "Count"
    col_lbl = val_meta["label_fa"] if lang == "fa" else val_meta["label_en"]
    if lang == "fa":
        fa_map = {
            "sum": f"مجموع {col_lbl}",
            "avg": f"میانگین {col_lbl}",
            "min": f"کمینه {col_lbl}",
            "max": f"بیشینه {col_lbl}",
            "none": col_lbl,
        }
        return fa_map.get(a, f"{a.upper()}({col_lbl})")
    en_map = {
        "sum": f"Sum of {col_lbl}",
        "avg": f"Avg of {col_lbl}",
        "min": f"Min of {col_lbl}",
        "max": f"Max of {col_lbl}",
        "none": col_lbl,
    }
    return en_map.get(a, f"{a.upper()}({col_lbl})")


def _format_filter_label(col_meta: dict, op: str, value, lang: str = "en") -> str:
    cname = col_meta["label_fa"] if lang == "fa" else col_meta["label_en"]
    if lang == "fa":
        op_map = {
            "eq": f"{cname} = {value}",
            "neq": f"{cname} ≠ {value}",
            "contains": f"{cname} شامل «{value}»",
            "not_contains": f"{cname} شامل «{value}» نباشد",
            "starts_with": f"{cname} شروع با «{value}»",
            "gt": f"{cname} > {value}",
            "gte": f"{cname} ≥ {value}",
            "lt": f"{cname} < {value}",
            "lte": f"{cname} ≤ {value}",
            "is_null": f"{cname} تهی باشد",
            "is_not_null": f"{cname} تهی نباشد",
            "in": f"{cname} در ({', '.join(map(str, value if isinstance(value, list) else [value]))})",
        }
    else:
        op_map = {
            "eq": f"{cname} = {value}",
            "neq": f"{cname} != {value}",
            "contains": f"{cname} contains '{value}'",
            "not_contains": f"{cname} not contains '{value}'",
            "starts_with": f"{cname} starts with '{value}'",
            "gt": f"{cname} > {value}",
            "gte": f"{cname} >= {value}",
            "lt": f"{cname} < {value}",
            "lte": f"{cname} <= {value}",
            "is_null": f"{cname} is empty",
            "is_not_null": f"{cname} is not empty",
            "in": f"{cname} in ({', '.join(map(str, value if isinstance(value, list) else [value]))})",
        }
    return op_map.get(op, f"{cname} {op} {value}")


def _infer_chart(rows: list[dict], question: str, forced_type: str | None = None, forced_title: str | None = None) -> dict | None:
    if not rows or len(rows) < 1 or len(rows) > 60:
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
    elif "bubble" in q_lower or "حبابی" in q_lower:
        chart_type = "bubble"
    elif any(w in q_lower for w in ("scatter", "correlation", " vs ", "versus", "پراکندگی")):
        chart_type = "scatter"
    elif any(w in q_lower for w in ("radar", "spider", "رادار")):
        chart_type = "radar"
    elif any(w in q_lower for w in ("polar", "radial", "قطبی")):
        chart_type = "polarArea"
    elif "horizontal" in q_lower or "افقی" in q_lower:
        chart_type = "horizontalBar"
    elif any(w in q_lower for w in ("donut", "doughnut", "ring", "دونات")):
        chart_type = "doughnut"
    elif any(w in q_lower for w in ("pie", "دایره", "دایره‌ای", "دایره ای")):
        chart_type = "pie"
    elif any(w in q_lower for w in ("line", "trend", "over time", "timeline", "by date", "by month", "by year", "خطی")):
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

        # Built-in real-world databases (in-memory SQLite)
        self.builtin_conns = {
            "core_app_fa": _build_core_app_fa_db(),
            "enterprise_erp": _build_enterprise_erp_db(),
            "moviestream": _build_moviestream_db(),
        }
        self.active_builtin_id = os.environ.get("DEFAULT_DB", "core_app_fa")
        if self.active_builtin_id not in self.builtin_conns:
            self.active_builtin_id = "core_app_fa"

        self.rag_chunks = _load_rag_chunks()

        # Optional live external SQLite file connection (e.g. Chinook, Northwind, Sakila)
        self.sqlite_file_conn = None
        self.sqlite_file_info = None

        # Optional live Oracle Database connection
        self.oracle_conn = None
        self.oracle_info = None

        # Auto-connect SQLite file if provided
        if os.environ.get("SQLITE_DB_PATH") and os.path.isfile(os.environ["SQLITE_DB_PATH"]):
            try:
                self.connect_sqlite_file(os.environ["SQLITE_DB_PATH"])
            except Exception as e:
                print(f"[sqlite] Startup auto-connect skipped ({e})", flush=True)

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
    # Schema Introspection (Oracle, External SQLite, Built-in SQLite)
    # ------------------------------------------------------------------
    def _introspect_sqlite(self, conn: sqlite3.Connection) -> tuple[str, list[dict]]:
        cur = conn.cursor()
        rows = cur.execute(
            "SELECT name, type, sql FROM sqlite_master WHERE type IN ('table', 'view') AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
        ddl_parts = []
        tables_meta = []
        for name, obj_type, create_sql in rows[:60]:
            if create_sql:
                ddl_parts.append(create_sql.strip().rstrip(";") + ";")
            cnt = 0
            try:
                cnt = cur.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]
            except Exception:
                pass
            col_rows = cur.execute(f'PRAGMA table_info("{name}")').fetchall()
            cols_meta = []
            for cr in col_rows:
                cname = cr[1]
                dtype = cr[2] or "TEXT"
                lbl_en, lbl_fa = _col_labels(cname)
                cols_meta.append(
                    {
                        "name": cname,
                        "type": dtype,
                        "is_numeric": _is_numeric_type(dtype),
                        "label_en": lbl_en,
                        "label_fa": lbl_fa,
                    }
                )
            tables_meta.append(
                {
                    "name": name,
                    "type": obj_type,
                    "rows": cnt,
                    "columns": [c["name"] for c in cols_meta],
                    "column_meta": cols_meta,
                }
            )
        return "\n\n".join(ddl_parts), tables_meta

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
        for tname in sorted(by_table.keys())[:50]:
            cols = by_table[tname]
            col_defs = []
            cols_meta = []
            for cname, dtype, comment in cols:
                c_str = f'    "{cname}" {dtype}'
                if comment:
                    c_str += f" -- {str(comment).strip()[:100]}"
                col_defs.append(c_str)
                lbl_en, lbl_fa = _col_labels(cname, comment)
                cols_meta.append(
                    {
                        "name": cname,
                        "type": dtype,
                        "is_numeric": _is_numeric_type(dtype),
                        "label_en": lbl_en,
                        "label_fa": lbl_fa,
                    }
                )
            ddl_lines.append(f'CREATE TABLE "{owner}"."{tname}" (\n' + ",\n".join(col_defs) + "\n);")
            tables_meta.append(
                {
                    "name": tname,
                    "owner": owner,
                    "columns": [c["name"] for c in cols_meta],
                    "column_meta": cols_meta,
                }
            )

        return "\n\n".join(ddl_lines), tables_meta

    # ------------------------------------------------------------------
    # Database Connection Switching
    # ------------------------------------------------------------------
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
            raise RuntimeError("Python package 'oracledb' is not installed. Run: pip install oracledb")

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
        return {"connected": False, "db_type": self._active_db_mode()}

    def connect_sqlite_file(self, path: str, label: str = "") -> dict:
        p = os.path.abspath(os.path.expanduser((path or "").strip()))
        if not p or not os.path.isfile(p):
            raise ValueError(f"SQLite database file not found: {path}")
        conn = sqlite3.connect(f"file:{p}?mode=ro", uri=True, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        ddl, tables_meta = self._introspect_sqlite(conn)
        if not tables_meta:
            conn.close()
            raise ValueError(f"No tables found in SQLite database: {p}")

        with self.lock:
            if self.oracle_conn is not None:
                try:
                    self.oracle_conn.close()
                except Exception:
                    pass
                self.oracle_conn = None
                self.oracle_info = None
            if self.sqlite_file_conn is not None:
                try:
                    self.sqlite_file_conn.close()
                except Exception:
                    pass
            self.sqlite_file_conn = conn
            self.sqlite_file_info = {
                "path": p,
                "label": label.strip() or os.path.basename(p),
                "schema_ddl": ddl,
                "tables": tables_meta,
            }

        return {
            "connected": True,
            "db_type": "sqlite_file",
            "label": self.sqlite_file_info["label"],
            "path": p,
            "table_count": len(tables_meta),
            "tables": [t["name"] for t in tables_meta],
        }

    def switch_builtin_db(self, db_id: str) -> dict:
        if db_id not in self.builtin_conns:
            raise ValueError(f"Unknown built-in database '{db_id}'. Options: {list(self.builtin_conns.keys())}")
        with self.lock:
            if self.oracle_conn is not None:
                try:
                    self.oracle_conn.close()
                except Exception:
                    pass
                self.oracle_conn = None
                self.oracle_info = None
            if self.sqlite_file_conn is not None:
                try:
                    self.sqlite_file_conn.close()
                except Exception:
                    pass
                self.sqlite_file_conn = None
                self.sqlite_file_info = None
            self.active_builtin_id = db_id
        return self.get_meta()

    def _active_db_mode(self) -> str:
        if self.oracle_conn is not None and self.oracle_info is not None:
            return "oracle"
        if self.sqlite_file_conn is not None and self.sqlite_file_info is not None:
            return "sqlite_file"
        return "builtin"

    def _active_sqlite_conn(self) -> sqlite3.Connection:
        if self.sqlite_file_conn is not None:
            return self.sqlite_file_conn
        return self.builtin_conns[self.active_builtin_id]

    def _active_tables_meta(self) -> list[dict]:
        if self.oracle_conn is not None and self.oracle_info is not None:
            return self.oracle_info["tables"]
        if self.sqlite_file_conn is not None and self.sqlite_file_info is not None:
            return self.sqlite_file_info["tables"]
        with self.lock:
            _, tables_meta = self._introspect_sqlite(self.builtin_conns[self.active_builtin_id])
        return tables_meta

    def _active_dialect_and_schema(self) -> tuple[str, str, list[str]]:
        if self.oracle_conn is not None and self.oracle_info is not None:
            return (
                "Oracle SQL (use FETCH FIRST N ROWS ONLY, never LIMIT)",
                self.oracle_info["schema_ddl"] or f"-- No tables found in schema {self.oracle_info['owner']}",
                [t["name"] for t in self.oracle_info["tables"]],
            )
        if self.sqlite_file_conn is not None and self.sqlite_file_info is not None:
            return (
                "SQLite SQL",
                self.sqlite_file_info["schema_ddl"],
                [t["name"] for t in self.sqlite_file_info["tables"]],
            )
        with self.lock:
            ddl, tables_meta = self._introspect_sqlite(self.builtin_conns[self.active_builtin_id])
        return ("SQLite SQL", ddl, [t["name"] for t in tables_meta])

    def _resolve_table(self, requested: str | None) -> dict:
        tables = self._active_tables_meta()
        if not tables:
            raise ValueError("No tables available in the active database.")
        if requested:
            for t in tables:
                if t["name"] == requested:
                    return t
            for t in tables:
                if t["name"].lower() == requested.lower():
                    return t
            raise ValueError(f"Unknown table: {requested}")
        if self._active_db_mode() == "builtin":
            def_t = BUILTIN_DBS[self.active_builtin_id]["default_table"]
            for t in tables:
                if t["name"].lower() == def_t.lower():
                    return t
        return tables[0]

    def _quote_table(self, table_name: str) -> str:
        if self.oracle_conn is not None and self.oracle_info is not None:
            return f'"{self.oracle_info["owner"]}"."{table_name}"'
        return f'"{table_name}"'

    def _run_select(self, sql: str, params=None, max_rows: int = 200) -> list[dict]:
        q = _strip_sql_fences(sql)
        if not _is_readonly_select(q):
            raise ValueError("Only read-only SELECT queries are permitted.")

        with self.lock:
            if self.oracle_conn is not None:
                cur = self.oracle_conn.cursor()
                try:
                    if params:
                        cur.execute(q, params)
                    else:
                        cur.execute(q)
                    cols = [d[0] for d in (cur.description or [])]
                    raw_rows = cur.fetchmany(max_rows)
                    return [{cols[i]: _json_safe(r[i]) for i in range(len(cols))} for r in raw_rows]
                finally:
                    cur.close()
            else:
                conn = self._active_sqlite_conn()
                cur = conn.execute(q, params or [])
                rows = cur.fetchmany(max_rows)
                return [{k: _json_safe(r[k]) for k in r.keys()} for r in rows]

    # ------------------------------------------------------------------
    # Interactive Report Engine (Filters, Row Search, Sort, Pagination, Charts)
    # ------------------------------------------------------------------
    def _build_where_clause(
        self,
        table_meta: dict,
        filters: list[dict],
        row_search: dict | None,
        is_oracle: bool,
    ) -> tuple[str, list | dict]:
        col_lookup = {c["name"].lower(): c for c in table_meta["column_meta"]}
        clauses = []
        params_list = []
        params_dict = {}

        def add_param(val):
            if is_oracle:
                key = f"p{len(params_dict)}"
                params_dict[key] = val
                return f":{key}"
            params_list.append(val)
            return "?"

        for f in filters or []:
            if not isinstance(f, dict) or not f.get("enabled", True):
                continue
            raw_col = str(f.get("column") or "").strip()
            col_meta = col_lookup.get(raw_col.lower())
            if not col_meta:
                continue
            col_q = f'"{col_meta["name"]}"'
            op = str(f.get("op") or "eq").strip().lower()
            val = f.get("value")

            if op == "is_null":
                if is_oracle:
                    clauses.append(f"({col_q} IS NULL OR TRIM(TO_CHAR({col_q})) IS NULL)")
                else:
                    clauses.append(f"({col_q} IS NULL OR TRIM(CAST({col_q} AS TEXT)) = '')")
            elif op == "is_not_null":
                if is_oracle:
                    clauses.append(f"({col_q} IS NOT NULL AND TRIM(TO_CHAR({col_q})) IS NOT NULL)")
                else:
                    clauses.append(f"({col_q} IS NOT NULL AND TRIM(CAST({col_q} AS TEXT)) != '')")
            elif op == "eq":
                if col_meta["is_numeric"]:
                    try:
                        val = float(val) if "." in str(val) else int(val)
                    except Exception:
                        pass
                p = add_param(val)
                clauses.append(f"{col_q} = {p}")
            elif op == "neq":
                if col_meta["is_numeric"]:
                    try:
                        val = float(val) if "." in str(val) else int(val)
                    except Exception:
                        pass
                p = add_param(val)
                clauses.append(f"({col_q} IS NULL OR {col_q} != {p})")
            elif op == "contains":
                p = add_param(f"%{str(val or '').lower()}%")
                if is_oracle:
                    clauses.append(f"LOWER(TO_CHAR({col_q})) LIKE {p}")
                else:
                    clauses.append(f"LOWER(CAST({col_q} AS TEXT)) LIKE {p}")
            elif op == "not_contains":
                p = add_param(f"%{str(val or '').lower()}%")
                if is_oracle:
                    clauses.append(f"({col_q} IS NULL OR LOWER(TO_CHAR({col_q})) NOT LIKE {p})")
                else:
                    clauses.append(f"({col_q} IS NULL OR LOWER(CAST({col_q} AS TEXT)) NOT LIKE {p})")
            elif op == "starts_with":
                p = add_param(f"{str(val or '').lower()}%")
                if is_oracle:
                    clauses.append(f"LOWER(TO_CHAR({col_q})) LIKE {p}")
                else:
                    clauses.append(f"LOWER(CAST({col_q} AS TEXT)) LIKE {p}")
            elif op in ("gt", "gte", "lt", "lte"):
                sym = {"gt": ">", "gte": ">=", "lt": "<", "lte": "<="}[op]
                if col_meta["is_numeric"]:
                    try:
                        val = float(val) if "." in str(val) else int(val)
                    except Exception:
                        pass
                p = add_param(val)
                clauses.append(f"{col_q} {sym} {p}")
            elif op == "in":
                vals = val if isinstance(val, list) else [x.strip() for x in str(val or "").split(",") if x.strip()]
                if vals:
                    placeholders = []
                    for item in vals[:50]:
                        if col_meta["is_numeric"]:
                            try:
                                item = float(item) if "." in str(item) else int(item)
                            except Exception:
                                pass
                        placeholders.append(add_param(item))
                    clauses.append(f"{col_q} IN ({', '.join(placeholders)})")

        # Row Search / Column-Scoped Search (matching APEX Row Search + Column Pills)
        if isinstance(row_search, dict):
            q_text = str(row_search.get("query") or "").strip()
            q_col = str(row_search.get("column") or "").strip()
            if q_text:
                like_val = f"%{q_text.lower()}%"
                if q_col and q_col.lower() in col_lookup:
                    cname = col_lookup[q_col.lower()]["name"]
                    p = add_param(like_val)
                    if is_oracle:
                        clauses.append(f'LOWER(TO_CHAR("{cname}")) LIKE {p}')
                    else:
                        clauses.append(f'LOWER(CAST("{cname}" AS TEXT)) LIKE {p}')
                else:
                    or_parts = []
                    for c in table_meta["column_meta"]:
                        p = add_param(like_val)
                        if is_oracle:
                            or_parts.append(f'LOWER(TO_CHAR("{c["name"]}")) LIKE {p}')
                        else:
                            or_parts.append(f'LOWER(CAST("{c["name"]}" AS TEXT)) LIKE {p}')
                    if or_parts:
                        clauses.append("(" + " OR ".join(or_parts) + ")")

        where_sql = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        return where_sql, (params_dict if is_oracle else params_list)

    def _compute_report_chart(
        self,
        table_meta: dict,
        where_sql: str,
        params,
        chart_config: dict | None,
        is_oracle: bool,
        lang: str = "en",
    ) -> tuple[dict | None, str]:
        if not chart_config or not chart_config.get("enabled"):
            return None, ""

        cols = table_meta["column_meta"]
        col_lookup = {c["name"].lower(): c for c in cols}
        text_cols = [c for c in cols if not c["is_numeric"]]
        num_cols = [c for c in cols if c["is_numeric"]]

        ctype = _normalize_chart_type(chart_config.get("type") or "bar")
        agg = str(chart_config.get("aggregation") or "count").lower()
        if agg not in SUPPORTED_AGGREGATIONS:
            agg = "count"

        # Resolve label column (prefer meaningful non-identifier categorical columns over ID/code/date)
        lbl_req = str(chart_config.get("label_column") or "").strip()
        lbl_meta = col_lookup.get(lbl_req.lower()) if lbl_req else None
        if not lbl_meta:
            non_id_cat = [c for c in text_cols if not _is_identifier_column(c) and not _is_date_column(c)]
            non_id_text = [c for c in text_cols if not _is_identifier_column(c)]
            if non_id_cat:
                lbl_meta = non_id_cat[0]
            elif non_id_text:
                lbl_meta = non_id_text[0]
            else:
                lbl_meta = text_cols[-1] if text_cols else cols[0]
        lbl_col = lbl_meta["name"]

        # Resolve value column
        val_req = str(chart_config.get("value_column") or "*").strip()
        val_meta = col_lookup.get(val_req.lower()) if val_req and val_req != "*" else None
        if agg != "count" and not val_meta:
            if num_cols:
                val_meta = num_cols[-1]
            else:
                agg = "count"
        val_col = val_meta["name"] if val_meta else "*"

        # Optional extra detail column (e.g. PAGE_NUMBER / شماره صفحه alongside pie/bar slices!)
        extra_req = str(chart_config.get("extra_column") or "").strip()
        extra_meta = col_lookup.get(extra_req.lower()) if extra_req else None
        extra_col = extra_meta["name"] if extra_meta else ""

        tref = self._quote_table(table_meta["name"])
        sort_by = str(chart_config.get("sort_by") or "value_desc").lower()

        # Scatter / Bubble mode with 2-3 numeric columns (unaggregated or grouped)
        if ctype in ("scatter", "bubble") and len(num_cols) >= 2:
            x_meta = col_lookup.get(str(chart_config.get("x_column") or "").lower()) or num_cols[0]
            y_meta = col_lookup.get(str(chart_config.get("y_column") or "").lower()) or (num_cols[1] if num_cols[1]["name"] != x_meta["name"] else num_cols[0])
            r_meta = col_lookup.get(str(chart_config.get("r_column") or "").lower()) or (num_cols[2] if len(num_cols) >= 3 else y_meta)
            lim = "FETCH FIRST 60 ROWS ONLY" if is_oracle else "LIMIT 60"
            chart_sql = (
                f'SELECT COALESCE(CAST("{lbl_col}" AS {"VARCHAR2(200)" if is_oracle else "TEXT"}), \'(Empty)\') AS LBL, '
                f'"{x_meta["name"]}" AS X_VAL, "{y_meta["name"]}" AS Y_VAL, "{r_meta["name"]}" AS R_VAL '
                f"FROM {tref}{where_sql} {lim}"
            )
            crows = self._run_select(chart_sql, params=params, max_rows=60)
            if not crows:
                return None, chart_sql
            labels = [str(r["LBL"]) for r in crows]
            xs = [round(float(r["X_VAL"] or 0), 2) for r in crows]
            ys = [round(float(r["Y_VAL"] or 0), 2) for r in crows]
            rs = [round(float(r["R_VAL"] or 1), 2) for r in crows]
            lbl_disp = lbl_meta["label_fa"] if lang == "fa" else lbl_meta["label_en"]
            x_disp = x_meta["label_fa"] if lang == "fa" else x_meta["label_en"]
            y_disp = y_meta["label_fa"] if lang == "fa" else y_meta["label_en"]
            title = chart_config.get("title") or f"{y_disp} vs {x_disp} ({lbl_disp})"
            return {
                "type": ctype,
                "supported_types": list(SUPPORTED_CHART_TYPES),
                "title": title,
                "label_key": lbl_col,
                "value_key": y_meta["name"],
                "labels": labels,
                "values": ys,
                "x_key": x_disp,
                "y_key": y_disp,
                "r_key": r_meta["label_fa"] if lang == "fa" else r_meta["label_en"],
                "x_values": xs,
                "y_values": ys,
                "r_values": rs,
                "extra_column": extra_col,
                "extra_label": (extra_meta["label_fa"] if lang == "fa" else extra_meta["label_en"]) if extra_meta else "",
                "extra_values": [],
            }, chart_sql

        # Standard grouped aggregation or direct row values
        if agg == "none" and val_meta:
            val_expr = f'"{val_col}"'
            extra_expr = f', "{extra_col}" AS EXTRA_VAL' if extra_col else ""
            order_sql = {
                "value_desc": "ORDER BY VAL DESC",
                "value_asc": "ORDER BY VAL ASC",
                "label_asc": "ORDER BY LBL ASC",
                "label_desc": "ORDER BY LBL DESC",
            }.get(sort_by, "ORDER BY VAL DESC")
            lim = "FETCH FIRST 40 ROWS ONLY" if is_oracle else "LIMIT 40"
            lbl_cast = f'COALESCE(TO_CHAR("{lbl_col}"), \'(Empty)\')' if is_oracle else f'COALESCE(CAST("{lbl_col}" AS TEXT), \'(Empty)\')'
            chart_sql = f"SELECT {lbl_cast} AS LBL, {val_expr} AS VAL{extra_expr} FROM {tref}{where_sql} {order_sql} {lim}"
        else:
            if agg == "count" or val_col == "*":
                agg_expr = "COUNT(*)"
            else:
                agg_expr = f'{agg.upper()}("{val_col}")'
            if extra_col:
                if is_oracle:
                    extra_expr = f', LISTAGG(TO_CHAR("{extra_col}"), \', \') WITHIN GROUP (ORDER BY "{extra_col}") AS EXTRA_VAL'
                else:
                    extra_expr = f', GROUP_CONCAT("{extra_col}", \', \') AS EXTRA_VAL'
            else:
                extra_expr = ""
            order_sql = {
                "value_desc": "ORDER BY VAL DESC",
                "value_asc": "ORDER BY VAL ASC",
                "label_asc": "ORDER BY LBL ASC",
                "label_desc": "ORDER BY LBL DESC",
            }.get(sort_by, "ORDER BY VAL DESC")
            lim = "FETCH FIRST 40 ROWS ONLY" if is_oracle else "LIMIT 40"
            lbl_cast = f'COALESCE(TO_CHAR("{lbl_col}"), \'(Empty)\')' if is_oracle else f'COALESCE(CAST("{lbl_col}" AS TEXT), \'(Empty)\')'
            chart_sql = (
                f"SELECT {lbl_cast} AS LBL, {agg_expr} AS VAL{extra_expr} "
                f"FROM {tref}{where_sql} GROUP BY {lbl_cast} {order_sql} {lim}"
            )

        crows = self._run_select(chart_sql, params=params, max_rows=40)
        if not crows:
            return None, chart_sql

        labels = [str(r["LBL"]) for r in crows]
        values = [round(float(r["VAL"] or 0), 2) for r in crows]
        extra_values = [str(r.get("EXTRA_VAL") or "") for r in crows] if extra_col else []

        lbl_disp = lbl_meta["label_fa"] if lang == "fa" else lbl_meta["label_en"]
        if agg == "count" or not val_meta:
            val_disp = "تعداد" if lang == "fa" else "Count"
        else:
            val_disp = f"{agg.upper()}({val_meta['label_fa'] if lang == 'fa' else val_meta['label_en']})"
        default_title = f"{val_disp} بر اساس {lbl_disp}" if lang == "fa" else f"{val_disp} by {lbl_disp}"
        if extra_meta:
            ex_disp = extra_meta["label_fa"] if lang == "fa" else extra_meta["label_en"]
            default_title += f" ({ex_disp})"

        return {
            "type": ctype,
            "supported_types": list(SUPPORTED_CHART_TYPES),
            "title": chart_config.get("title") or default_title,
            "label_key": lbl_col,
            "value_key": val_col,
            "aggregation": agg,
            "labels": labels,
            "values": values,
            "extra_column": extra_col,
            "extra_label": (extra_meta["label_fa"] if lang == "fa" else extra_meta["label_en"]) if extra_meta else "",
            "extra_values": extra_values,
            "x_key": lbl_disp,
            "y_key": val_disp,
            "r_key": val_disp,
            "x_values": list(range(1, len(labels) + 1)),
            "y_values": values,
            "r_values": values,
            "show_values": bool(chart_config.get("show_values", True)),
            "show_labels": bool(chart_config.get("show_labels", True)),
        }, chart_sql

    def run_report_query(self, payload: dict) -> dict:
        t0 = time.time()
        is_oracle = self.oracle_conn is not None
        lang = (payload.get("lang") or "en").lower()
        table_meta = self._resolve_table(payload.get("table"))
        tname = table_meta["name"]
        tref = self._quote_table(tname)
        col_lookup = {c["name"].lower(): c for c in table_meta["column_meta"]}

        # Custom SQL override (when AI generated a cross-table JOIN query)
        custom_sql = _strip_sql_fences(payload.get("custom_sql") or "")
        if custom_sql:
            rows = self._run_select(custom_sql, max_rows=200)
            total = len(rows)
            page_size = max(5, min(100, int(payload.get("page_size") or 15)))
            page = max(1, int(payload.get("page") or 1))
            start_idx = (page - 1) * page_size
            page_rows = rows[start_idx : start_idx + page_size]
            cols_out = list(rows[0].keys()) if rows else []
            chart_cfg = payload.get("chart_config") or {}
            chart = None
            if chart_cfg.get("enabled") and rows:
                chart = _infer_chart(rows, chart_cfg.get("title") or "", chart_cfg.get("type"), chart_cfg.get("title"))
            return {
                "table": tname,
                "columns": [{"name": c, "label_en": _col_labels(c)[0], "label_fa": _col_labels(c)[1], "type": "TEXT", "is_numeric": False} for c in cols_out],
                "visible_columns": cols_out,
                "rows": page_rows,
                "total_rows": total,
                "page": page,
                "page_size": page_size,
                "start_row": (start_idx + 1) if page_rows else 0,
                "end_row": start_idx + len(page_rows),
                "filters": payload.get("filters") or [],
                "chart": chart,
                "sql": custom_sql,
                "chart_sql": "",
                "custom_sql": custom_sql,
                "latency_s": round(time.time() - t0, 3),
            }

        filters = payload.get("filters") or []
        normalized_filters = []
        for idx, f in enumerate(filters):
            if not isinstance(f, dict):
                continue
            col_meta = col_lookup.get(str(f.get("column") or "").lower())
            if not col_meta:
                continue
            op = str(f.get("op") or "eq").lower()
            if op not in SUPPORTED_FILTER_OPS:
                continue
            val = f.get("value")
            lbl = f.get("label") or _format_filter_label(col_meta, op, val, lang=lang)
            normalized_filters.append(
                {
                    "id": f.get("id") or f"f_{idx}_{col_meta['name']}",
                    "column": col_meta["name"],
                    "op": op,
                    "value": val,
                    "enabled": bool(f.get("enabled", True)),
                    "label": lbl,
                }
            )

        row_search = payload.get("row_search") or None
        where_sql, params = self._build_where_clause(table_meta, normalized_filters, row_search, is_oracle)

        # Total row count
        count_sql = f"SELECT COUNT(*) AS CNT FROM {tref}{where_sql}"
        cnt_rows = self._run_select(count_sql, params=params, max_rows=1)
        total_rows = int(cnt_rows[0]["CNT"]) if cnt_rows else 0

        # Visible columns
        req_vis = payload.get("visible_columns") or []
        vis_cols = [col_lookup[c.lower()]["name"] for c in req_vis if isinstance(c, str) and c.lower() in col_lookup]
        if not vis_cols:
            vis_cols = [c["name"] for c in table_meta["column_meta"]]

        # Sorting
        sort_by = str(payload.get("sort_by") or "").strip()
        sort_dir = "DESC" if str(payload.get("sort_dir") or "asc").upper() == "DESC" else "ASC"
        order_sql = ""
        if sort_by and sort_by.lower() in col_lookup:
            order_sql = f' ORDER BY "{col_lookup[sort_by.lower()]["name"]}" {sort_dir}'

        # Pagination
        page_size = max(5, min(100, int(payload.get("page_size") or 15)))
        total_pages = max(1, math.ceil(total_rows / page_size)) if total_rows else 1
        page = max(1, min(total_pages, int(payload.get("page") or 1)))
        offset = (page - 1) * page_size

        select_cols_sql = ", ".join(f'"{c["name"]}"' for c in table_meta["column_meta"])
        if is_oracle:
            data_sql = f"SELECT {select_cols_sql} FROM {tref}{where_sql}{order_sql} OFFSET {offset} ROWS FETCH NEXT {page_size} ROWS ONLY"
        else:
            data_sql = f"SELECT {select_cols_sql} FROM {tref}{where_sql}{order_sql} LIMIT {page_size} OFFSET {offset}"

        rows = self._run_select(data_sql, params=params, max_rows=page_size)
        chart_cfg = payload.get("chart_config") or None
        chart_data, chart_sql = self._compute_report_chart(table_meta, where_sql, params, chart_cfg, is_oracle, lang=lang)

        return {
            "table": tname,
            "columns": table_meta["column_meta"],
            "visible_columns": vis_cols,
            "rows": rows,
            "total_rows": total_rows,
            "page": page,
            "page_size": page_size,
            "total_pages": total_pages,
            "start_row": (offset + 1) if rows else 0,
            "end_row": offset + len(rows),
            "filters": normalized_filters,
            "sort_by": sort_by if sort_by.lower() in col_lookup else "",
            "sort_dir": sort_dir.lower(),
            "chart": chart_data,
            "chart_config": chart_cfg,
            "sql": data_sql,
            "chart_sql": chart_sql,
            "custom_sql": "",
            "latency_s": round(time.time() - t0, 3),
        }

    def _sample_column_values(self, table_meta: dict, is_oracle: bool) -> dict[str, list]:
        samples = {}
        tref = self._quote_table(table_meta["name"])
        lim = "FETCH FIRST 8 ROWS ONLY" if is_oracle else "LIMIT 8"
        for c in table_meta["column_meta"][:12]:
            if c["is_numeric"]:
                continue
            try:
                rows = self._run_select(
                    f'SELECT DISTINCT "{c["name"]}" AS V FROM {tref} WHERE "{c["name"]}" IS NOT NULL {lim}',
                    max_rows=8,
                )
                vals = [r["V"] for r in rows if r.get("V") is not None and str(r.get("V")).strip() != ""]
                if vals:
                    samples[c["name"]] = vals
            except Exception:
                pass
        return samples

    def _db_attribution_meta(self) -> tuple[str, str]:
        mode = self._active_db_mode()
        if mode == "oracle" and self.oracle_info:
            return "Oracle Database", f"Oracle ({self.oracle_info['owner']}@{self.oracle_info['dsn']})"
        if mode == "sqlite_file" and self.sqlite_file_info:
            return "SQLite", f"SQLite ({self.sqlite_file_info['label']})"
        binfo = BUILTIN_DBS.get(self.active_builtin_id, {})
        return "SQLite", binfo.get("label_en") or self.active_builtin_id

    def _tables_in_sql(self, sql: str, valid_tables: list[str], fallback_table: str = "") -> list[str]:
        if not sql:
            return [fallback_table] if fallback_table else []
        found = []
        up = sql.upper()
        for t in valid_tables:
            if re.search(rf'(?:^|[^A-Z0-9_"]){re.escape(t.upper())}(?:[^A-Z0-9_"]|$)', up):
                found.append(t)
        if not found and fallback_table:
            found.append(fallback_table)
        return found

    def _build_attribution(
        self,
        *,
        status: str,
        verified: bool,
        tables_used: list[str] | None = None,
        row_count: int | None = None,
        sql_executed: str = "",
        chart_sql: str = "",
        sql_repaired: bool = False,
        filters_applied: list[str] | None = None,
        assumptions: list[str] | None = None,
        steps: list[dict] | None = None,
        citations: list[dict] | None = None,
    ) -> dict:
        db_engine, db_label = self._db_attribution_meta()
        return {
            "status": status,
            "verified": bool(verified),
            "model": self.model,
            "backend": self.backend,
            "db_engine": db_engine,
            "db_label": db_label,
            "tables_used": [t for t in (tables_used or []) if t],
            "row_count": row_count,
            "sql_executed": sql_executed or "",
            "chart_sql": chart_sql or "",
            "sql_repaired": bool(sql_repaired),
            "filters_applied": [f for f in (filters_applied or []) if f],
            "assumptions": [a for a in (assumptions or []) if a],
            "steps": steps or [],
            "citations": citations or [],
        }

    def _clean_plan_filters(self, raw_filters, col_lookup: dict, lang: str) -> list[dict]:
        cleaned = []
        if not isinstance(raw_filters, list):
            return cleaned
        ts_ms = int(time.time() * 1000)
        for idx, f in enumerate(raw_filters):
            if not isinstance(f, dict):
                continue
            cm = col_lookup.get(str(f.get("column") or "").lower())
            if not cm:
                continue
            op = str(f.get("op") or "eq").lower()
            if op not in SUPPORTED_FILTER_OPS:
                continue
            val = f.get("value")
            lbl = str(f.get("label") or "").strip() or _format_filter_label(cm, op, val, lang=lang)
            cleaned.append(
                {
                    "id": str(f.get("id") or f"ai_{ts_ms}_{idx}"),
                    "column": cm["name"],
                    "op": op,
                    "value": val,
                    "enabled": bool(f.get("enabled", True)),
                    "label": lbl,
                }
            )
        return cleaned

    def _merge_filters(self, cur_filters: list[dict], f_action: str, cleaned_new: list[dict]) -> list[dict]:
        act = (f_action or "keep").lower()
        if act == "clear":
            return []
        if act == "replace":
            return list(cleaned_new)
        if act == "add":
            existing_keys = {(f.get("column"), f.get("op"), str(f.get("value"))) for f in cur_filters}
            merged = list(cur_filters)
            for nf in cleaned_new:
                k = (nf["column"], nf["op"], str(nf["value"]))
                if k not in existing_keys:
                    merged.append(nf)
                    existing_keys.add(k)
            return merged
        return list(cur_filters)

    def _filtered_column_cardinalities(
        self,
        table_meta: dict,
        where_sql: str,
        params,
        candidate_cols: list[dict],
        is_oracle: bool,
    ) -> dict[str, int]:
        if not candidate_cols:
            return {}
        tref = self._quote_table(table_meta["name"])
        cols_slice = candidate_cols[:12]
        exprs = [f'COUNT(DISTINCT "{c["name"]}") AS "C_{i}"' for i, c in enumerate(cols_slice)]
        sql = f"SELECT {', '.join(exprs)} FROM {tref}{where_sql}"
        try:
            rows = self._run_select(sql, params=params, max_rows=1)
            if not rows:
                return {}
            row = rows[0]
            out = {}
            for i, c in enumerate(cols_slice):
                val = row.get(f"C_{i}")
                if val is not None:
                    out[c["name"]] = int(val)
            return out
        except Exception:
            return {}

    def _validate_chart_plan_ambiguity(
        self,
        *,
        prompt: str,
        table_meta: dict,
        cur_filters: list[dict],
        final_filters: list[dict],
        merged_chart: dict,
        cur_chart_cfg: dict,
        where_sql: str,
        params,
        filtered_rows_count: int,
        is_oracle: bool,
        lang: str,
    ) -> dict | None:
        """
        Post-plan deterministic guard preventing the LLM from silently defaulting a chart's
        grouping dimension (`label_column`) to an unmentioned identifier (e.g. ORDER_CODE /
        شماره سفارش), an equality-filtered constant column, or an arbitrary unmentioned category
        when multiple valid categorical dimensions exist.
        """
        if filtered_rows_count <= 0:
            return None

        cols = table_meta.get("column_meta") or []
        if not cols:
            return None
        col_lookup = {c["name"].lower(): c for c in cols}

        ctype = _normalize_chart_type(merged_chart.get("type") or "bar")
        if ctype in ("scatter", "bubble"):
            return None

        # Preserve chart-type switches on an already active chart (e.g. "نمودار میله ای هم" / "switch to doughnut")
        prev_lbl = str(cur_chart_cfg.get("label_column") or "").strip().lower()
        new_lbl = str(merged_chart.get("label_column") or "").strip().lower()
        cur_sig = [(f.get("column"), f.get("op"), str(f.get("value"))) for f in cur_filters if f.get("enabled", True)]
        fin_sig = [(f.get("column"), f.get("op"), str(f.get("value"))) for f in final_filters if f.get("enabled", True)]
        filters_changed = cur_sig != fin_sig
        if cur_chart_cfg.get("enabled") and prev_lbl and (not new_lbl or new_lbl == prev_lbl) and not filters_changed:
            return None

        lbl_req = str(merged_chart.get("label_column") or "").strip()
        lbl_meta = col_lookup.get(lbl_req.lower()) if lbl_req else None

        active_filters = [f for f in final_filters if f.get("enabled", True)]
        eq_filtered_cols = {f["column"].upper() for f in active_filters if f.get("op") in ("eq", "is_null")}
        all_filtered_cols = {f["column"].upper() for f in active_filters}
        cur_filtered_cols = {f["column"].upper() for f in cur_filters if f.get("enabled", True)}

        np = _norm_text(prompt)
        pl = prompt.lower()
        has_grouping_phrase = bool(
            re.search(r"\b(by|per|grouped\s+by|group\s+by|across|for\s+each|broken\s+down\s+by)\b", pl)
            or any(
                k in np
                for k in (
                    "بر اساس",
                    "به تفکیک",
                    "برحسب",
                    "بر حسب",
                    "گروه بندی",
                    "دسته بندی",
                    "به ازای هر",
                    "تفکیک",
                )
            )
        )

        text_cols = [c for c in cols if not c["is_numeric"]]
        cards = self._filtered_column_cardinalities(table_meta, where_sql, params, text_cols[:12], is_oracle)

        # If user explicitly named the chosen label_column (and it isn't solely a filter column
        # collapsed to a single constant value without an explicit grouping phrase), honor it.
        lbl_mentioned = bool(lbl_meta and _prompt_mentions_column(prompt, lbl_meta))
        if lbl_mentioned:
            lbl_up = lbl_meta["name"].upper()
            collapsed_filter_col = (
                lbl_up in eq_filtered_cols
                or (
                    lbl_up in all_filtered_cols
                    and filtered_rows_count > 1
                    and cards.get(lbl_meta["name"], 2) <= 1
                )
            )
            if not (collapsed_filter_col and not has_grouping_phrase):
                return None

        # Build ranked eligible categorical grouping candidates from the filtered subset
        cat_candidates = []
        date_candidates = []
        fallback_cats = []
        for c in text_cols:
            if _is_identifier_column(c):
                continue
            cname_up = c["name"].upper()
            if cname_up in eq_filtered_cols:
                continue
            distinct_cnt = cards.get(c["name"])
            if not _is_date_column(c):
                fallback_cats.append(c)
            if filtered_rows_count > 1 and distinct_cnt is not None and distinct_cnt <= 1:
                continue
            if _is_date_column(c):
                date_candidates.append(c)
            else:
                cat_candidates.append(c)

        # Prefer clean lower-cardinality grouping dimensions (e.g. REGION / CATEGORY / MACHINE_TYPE)
        # over near-unique high-cardinality text columns (e.g. COMPANY_NAME / FULL_NAME)
        if filtered_rows_count > 2 and cards:
            cat_candidates.sort(
                key=lambda c: (
                    1 if cards.get(c["name"], 0) >= filtered_rows_count else 0,
                    cards.get(c["name"], 999999),
                )
            )

        ordered_candidates = (
            (date_candidates + cat_candidates) if ctype == "line" else (cat_candidates + date_candidates)
        )
        if not ordered_candidates and not fallback_cats:
            return None

        extra_requested = bool(str(merged_chart.get("extra_column") or "").strip())

        # Evaluate deterministic chart-grouping ambiguity triggers
        missing_label = lbl_meta is None
        unmentioned_id = bool(lbl_meta and _is_identifier_column(lbl_meta))
        constant_or_eq_filtered = bool(
            lbl_meta
            and (
                lbl_meta["name"].upper() in eq_filtered_cols
                or (filtered_rows_count > 1 and cards.get(lbl_meta["name"], 2) <= 1)
            )
        )
        high_card_1to1 = bool(
            lbl_meta
            and filtered_rows_count >= 4
            and cards.get(lbl_meta["name"], 0) == filtered_rows_count
            and not extra_requested
            and any(1 < cards.get(c["name"], 0) < filtered_rows_count for c in cat_candidates)
        )
        ambiguous_multi_cat = bool(
            not extra_requested
            and not has_grouping_phrase
            and len(ordered_candidates) >= 2
            and not (lbl_meta and lbl_meta["name"].upper() in cur_filtered_cols and not filters_changed)
        )

        if not (missing_label or unmentioned_id or constant_or_eq_filtered or high_card_1to1 or ambiguous_multi_cat):
            return None

        # Resolve planned metric so suggestions preserve user's intended aggregation cleanly
        num_cols = [c for c in cols if c["is_numeric"] and not _is_identifier_column(c)]
        agg = str(merged_chart.get("aggregation") or "count").lower()
        if agg not in SUPPORTED_AGGREGATIONS:
            agg = "count"
        val_req = str(merged_chart.get("value_column") or "*").strip()
        val_meta = col_lookup.get(val_req.lower()) if val_req and val_req != "*" else None
        if agg != "count" and not val_meta:
            val_meta = num_cols[-1] if num_cols else None
            if not val_meta:
                agg = "count"
        val_col = val_meta["name"] if val_meta else "*"

        ctype_fa = CHART_TYPE_LABELS_FA.get(ctype, "نمودار")
        ctype_en = CHART_TYPE_LABELS_EN.get(ctype, "chart")
        metric_fa = _format_metric_label(agg, val_meta, "fa")
        metric_en = _format_metric_label(agg, val_meta, "en")

        chosen_cands = (ordered_candidates or fallback_cats)[:3]
        options = []
        for c in chosen_cands:
            c_fa = c["label_fa"]
            c_en = c["label_en"]
            opt_chart = {
                "enabled": True,
                "type": ctype,
                "label_column": c["name"],
                "value_column": val_col,
                "aggregation": agg,
                "extra_column": str(merged_chart.get("extra_column") or ""),
                "sort_by": str(merged_chart.get("sort_by") or "value_desc"),
                "title": f"{metric_fa} بر اساس {c_fa}" if lang == "fa" else f"{metric_en} by {c_en}",
            }
            options.append(
                {
                    "label": f"بر اساس {c_fa} ({metric_fa})" if lang == "fa" else f"By {c_en} ({metric_en})",
                    "prompt": (
                        f"{ctype_fa} {metric_fa} بر اساس {c_fa} را نمایش بده"
                        if lang == "fa"
                        else f"Show {ctype_en} of {metric_en} grouped by {c_en}"
                    ),
                    "resolved_plan": {
                        "view": "chart",
                        "filters_action": "keep",
                        "chart_config": opt_chart,
                        "answer": (
                            f"{ctype_fa} بر اساس {c_fa} و {metric_fa} نمایش داده می‌شود."
                            if lang == "fa"
                            else f"Showing {ctype_en} of {metric_en} grouped by {c_en}."
                        ),
                    },
                }
            )

        # Add a helpful 4th alternative-metric option on the top category when appropriate
        if chosen_cands and len(options) < 4:
            c0 = chosen_cands[0]
            alt_opt = None
            if agg != "count":
                # If value_column was only mentioned in a filter, offer another numeric metric or row count
                alt_num = next(
                    (nc for nc in num_cols if not val_meta or nc["name"] != val_meta["name"]),
                    None,
                )
                if val_meta and val_meta["name"].upper() in all_filtered_cols and alt_num:
                    alt_m_fa = _format_metric_label("sum", alt_num, "fa")
                    alt_m_en = _format_metric_label("sum", alt_num, "en")
                    alt_chart = {
                        "enabled": True,
                        "type": ctype,
                        "label_column": c0["name"],
                        "value_column": alt_num["name"],
                        "aggregation": "sum",
                        "extra_column": str(merged_chart.get("extra_column") or ""),
                        "sort_by": str(merged_chart.get("sort_by") or "value_desc"),
                        "title": f"{alt_m_fa} بر اساس {c0['label_fa']}" if lang == "fa" else f"{alt_m_en} by {c0['label_en']}",
                    }
                    alt_opt = {
                        "label": f"بر اساس {c0['label_fa']} ({alt_m_fa})" if lang == "fa" else f"By {c0['label_en']} ({alt_m_en})",
                        "prompt": (
                            f"{ctype_fa} {alt_m_fa} بر اساس {c0['label_fa']} را نمایش بده"
                            if lang == "fa"
                            else f"Show {ctype_en} of {alt_m_en} grouped by {c0['label_en']}"
                        ),
                        "resolved_plan": {
                            "view": "chart",
                            "filters_action": "keep",
                            "chart_config": alt_chart,
                            "answer": (
                                f"{ctype_fa} بر اساس {c0['label_fa']} و {alt_m_fa} نمایش داده می‌شود."
                                if lang == "fa"
                                else f"Showing {ctype_en} of {alt_m_en} grouped by {c0['label_en']}."
                            ),
                        },
                    }
                else:
                    cnt_chart = {
                        "enabled": True,
                        "type": ctype,
                        "label_column": c0["name"],
                        "value_column": "*",
                        "aggregation": "count",
                        "extra_column": str(merged_chart.get("extra_column") or ""),
                        "sort_by": str(merged_chart.get("sort_by") or "value_desc"),
                        "title": f"تعداد بر اساس {c0['label_fa']}" if lang == "fa" else f"Count by {c0['label_en']}",
                    }
                    alt_opt = {
                        "label": f"بر اساس {c0['label_fa']} (تعداد ردیف‌ها)" if lang == "fa" else f"By {c0['label_en']} (Row Count)",
                        "prompt": (
                            f"{ctype_fa} تعداد ردیف‌ها بر اساس {c0['label_fa']} را نمایش بده"
                            if lang == "fa"
                            else f"Show {ctype_en} of row count grouped by {c0['label_en']}"
                        ),
                        "resolved_plan": {
                            "view": "chart",
                            "filters_action": "keep",
                            "chart_config": cnt_chart,
                            "answer": (
                                f"{ctype_fa} تعداد ردیف‌ها بر اساس {c0['label_fa']} نمایش داده می‌شود."
                                if lang == "fa"
                                else f"Showing {ctype_en} of row count grouped by {c0['label_en']}."
                            ),
                        },
                    }
            elif num_cols:
                n0 = num_cols[0]
                sum_fa = _format_metric_label("sum", n0, "fa")
                sum_en = _format_metric_label("sum", n0, "en")
                sum_chart = {
                    "enabled": True,
                    "type": ctype,
                    "label_column": c0["name"],
                    "value_column": n0["name"],
                    "aggregation": "sum",
                    "extra_column": str(merged_chart.get("extra_column") or ""),
                    "sort_by": str(merged_chart.get("sort_by") or "value_desc"),
                    "title": f"{sum_fa} بر اساس {c0['label_fa']}" if lang == "fa" else f"{sum_en} by {c0['label_en']}",
                }
                alt_opt = {
                    "label": f"بر اساس {c0['label_fa']} ({sum_fa})" if lang == "fa" else f"By {c0['label_en']} ({sum_en})",
                    "prompt": (
                        f"{ctype_fa} {sum_fa} بر اساس {c0['label_fa']} را نمایش بده"
                        if lang == "fa"
                        else f"Show {ctype_en} of {sum_en} grouped by {c0['label_en']}"
                    ),
                    "resolved_plan": {
                        "view": "chart",
                        "filters_action": "keep",
                        "chart_config": sum_chart,
                        "answer": (
                            f"{ctype_fa} بر اساس {c0['label_fa']} و {sum_fa} نمایش داده می‌شود."
                            if lang == "fa"
                            else f"Showing {ctype_en} of {sum_en} grouped by {c0['label_en']}."
                        ),
                    },
                }
            if alt_opt:
                options.append(alt_opt)

        filter_labels = [f.get("label", "") for f in active_filters if f.get("label")]
        if lang == "fa":
            if filter_labels:
                question = (
                    f"فیلترهای {'، '.join(filter_labels)} اعمال شد ({filtered_rows_count} ردیف). "
                    f"ستون دسته‌بندی {ctype_fa} مشخص نشده است؛ بر اساس کدام ستون رسم شود؟"
                )
            else:
                question = f"ستون دسته‌بندی {ctype_fa} در درخواست مشخص نشده است؛ نمودار بر اساس کدام ستون رسم شود؟"
            if unmentioned_id and lbl_meta:
                reason = (
                    f"از انتخاب پیش‌فرض ستون شناسه «{lbl_meta['label_fa']}» که در درخواست شما ذکر نشده بود جلوگیری شد. "
                    "یکی از گزینه‌های زیر را انتخاب کنید یا نام ستون دلخواه را بنویسید."
                )
            elif constant_or_eq_filtered and lbl_meta:
                reason = f"ستون «{lbl_meta['label_fa']}» قبلاً روی یک مقدار ثابت فیلتر شده و برای دسته‌بندی نمودار مناسب نیست."
            else:
                cand_names = "، ".join(c["label_fa"] for c in chosen_cands)
                reason = f"ستون‌های دسته‌بندی معتبر در داده‌های فیلترشده: {cand_names}"
        else:
            if filter_labels:
                question = (
                    f"Filters applied ({', '.join(filter_labels)} — {filtered_rows_count} matching rows). "
                    f"Which column should the {ctype_en} group by?"
                )
            else:
                question = f"No grouping column was specified for the {ctype_en}. Which column should I group by?"
            if unmentioned_id and lbl_meta:
                reason = (
                    f"Prevented silently defaulting to unmentioned identifier column '{lbl_meta['label_en']}'. "
                    "Pick a grouping dimension below or type any column name."
                )
            elif constant_or_eq_filtered and lbl_meta:
                reason = f"Column '{lbl_meta['label_en']}' is already filtered to a single value and cannot meaningfully slice the chart."
            else:
                cand_names = ", ".join(c["label_en"] for c in chosen_cands)
                reason = f"Eligible grouping dimensions on filtered data: {cand_names}"

        return {
            "kind": "chart_grouping",
            "original_prompt": prompt,
            "question": question,
            "reason": reason,
            "pending_chart": {
                "enabled": True,
                "type": ctype,
                "value_column": val_col,
                "aggregation": agg,
                "extra_column": str(merged_chart.get("extra_column") or ""),
                "sort_by": str(merged_chart.get("sort_by") or "value_desc"),
            },
            "options": options,
        }

    def _enrich_llm_chart_clarification(
        self,
        *,
        prompt: str,
        plan: dict,
        clar_obj: dict,
        table_meta: dict,
        final_filters: list[dict],
        lang: str,
    ) -> None:
        """
        When the LLM natively returns action='clarify' for a chart command, infer the
        pending chart template and attach deterministic `resolved_plan` payloads to
        categorical options so clicking any option (or typing a short column name)
        resolves instantaneously with zero extra LLM round-trip.
        """
        cols = table_meta.get("column_meta") or []
        col_lookup = {c["name"].lower(): c for c in cols}
        plan_chart = plan.get("chart_config") if isinstance(plan.get("chart_config"), dict) else {}

        np = _norm_text(prompt)
        pl = prompt.lower()
        ctype = ""
        if plan_chart.get("type"):
            ctype = _normalize_chart_type(plan_chart.get("type"))
        elif any(k in np for k in ("نمودار", "chart", "pie", "bar", "line", "doughnut", "donut", "radar", "polar")):
            if any(k in np for k in ("دایره", "pie")):
                ctype = "pie"
            elif any(k in np for k in ("دونات", "doughnut", "donut")):
                ctype = "doughnut"
            elif any(k in np for k in ("افقی", "horizontal")):
                ctype = "horizontalBar"
            elif any(k in np for k in ("خطی", "line")):
                ctype = "line"
            elif any(k in np for k in ("قطبی", "polar")):
                ctype = "polarArea"
            elif any(k in np for k in ("رادار", "radar")):
                ctype = "radar"
            elif any(k in np for k in ("میله", "bar")):
                ctype = "bar"
            else:
                ctype = "bar"
        if not ctype or ctype in ("scatter", "bubble"):
            return

        # Infer optional extra_column (e.g. "شماره صفحه را هم نمایش بده" -> PAGE_NUMBER)
        extra_col = str(plan_chart.get("extra_column") or "").strip()
        if extra_col and extra_col.lower() not in col_lookup:
            extra_col = ""
        if not extra_col:
            extra_cues = ("را هم", "هم نمایش", "هم نشان", "با نمایش", "also show", "along with", "and show")
            if any(cue in np for cue in extra_cues):
                for c in cols:
                    if _prompt_mentions_column(prompt, c) and (_is_identifier_column(c) or c["is_numeric"]):
                        if not any(f.get("column", "").upper() == c["name"].upper() for f in final_filters):
                            extra_col = c["name"]
                            break

        # Infer metric (aggregation + value_column)
        agg = str(plan_chart.get("aggregation") or "").lower()
        val_req = str(plan_chart.get("value_column") or "").strip()
        val_meta = col_lookup.get(val_req.lower()) if val_req and val_req != "*" else None
        if agg not in SUPPORTED_AGGREGATIONS:
            agg = ""
        if not agg:
            filtered_num_cols = {f.get("column", "").upper() for f in final_filters if f.get("enabled", True)}
            want_sum = any(k in np for k in ("مجموع", "جمع", "sum", "total"))
            want_avg = any(k in np for k in ("میانگین", "متوسط", "avg", "average"))
            if want_sum or want_avg:
                mentioned_nums = [
                    c for c in cols
                    if c["is_numeric"] and not _is_identifier_column(c) and _prompt_mentions_column(prompt, c)
                ]
                non_filter_nums = [c for c in mentioned_nums if c["name"].upper() not in filtered_num_cols]
                chosen_num = (non_filter_nums or mentioned_nums or [None])[0]
                if chosen_num:
                    agg = "avg" if want_avg else "sum"
                    val_meta = chosen_num
            if not agg:
                agg = "count"
                val_meta = None
        if agg != "count" and not val_meta:
            agg = "count"
        val_col = val_meta["name"] if val_meta else "*"

        pending_chart = {
            "enabled": True,
            "type": ctype,
            "value_column": val_col,
            "aggregation": agg,
            "extra_column": extra_col,
            "sort_by": str(plan_chart.get("sort_by") or "value_desc"),
        }
        clar_obj["kind"] = "chart_grouping"
        clar_obj["pending_chart"] = pending_chart

        ctype_fa = CHART_TYPE_LABELS_FA.get(ctype, "نمودار")
        ctype_en = CHART_TYPE_LABELS_EN.get(ctype, "chart")
        metric_fa = _format_metric_label(agg, val_meta, "fa")
        metric_en = _format_metric_label(agg, val_meta, "en")

        for opt in clar_obj.get("options") or []:
            if not isinstance(opt, dict) or opt.get("resolved_plan"):
                continue
            lbl_txt = str(opt.get("label") or "")
            opt_prompt = str(opt.get("prompt") or "")
            matched = [c for c in cols if _prompt_mentions_column(lbl_txt, c)]
            if len(matched) != 1 or matched[0]["is_numeric"]:
                continue
            lbl_meta = matched[0]
            opt_extra = extra_col
            if not opt_extra and opt_prompt:
                for c in cols:
                    if c["name"] != lbl_meta["name"] and _prompt_mentions_column(opt_prompt, c) and (_is_identifier_column(c) or c["is_numeric"]):
                        opt_extra = c["name"]
                        break
            opt_chart = {
                "enabled": True,
                "type": ctype,
                "label_column": lbl_meta["name"],
                "value_column": val_col,
                "aggregation": agg,
                "extra_column": opt_extra,
                "sort_by": pending_chart["sort_by"],
                "title": (
                    f"{metric_fa} بر اساس {lbl_meta['label_fa']}"
                    if lang == "fa"
                    else f"{metric_en} by {lbl_meta['label_en']}"
                ),
            }
            opt["resolved_plan"] = {
                "view": "chart",
                "filters_action": "keep",
                "chart_config": opt_chart,
                "answer": (
                    f"{ctype_fa} بر اساس {lbl_meta['label_fa']} و {metric_fa} نمایش داده می‌شود."
                    if lang == "fa"
                    else f"Showing {ctype_en} of {metric_en} grouped by {lbl_meta['label_en']}."
                ),
            }

    def _try_freeform_chart_clarification(
        self,
        prompt: str,
        clar_ctx: dict,
        table_meta: dict,
        lang: str,
    ) -> dict | None:
        """
        If the user answers a `chart_grouping` clarification by typing a short column name
        (e.g. 'واحد تولید', 'بر اساس شماره سفارش', 'MACHINE_TYPE'), resolve it instantly
        with zero extra LLM call while keeping all active filters.
        """
        if not isinstance(clar_ctx, dict) or clar_ctx.get("kind") != "chart_grouping":
            return None
        pending = clar_ctx.get("pending_chart")
        if not isinstance(pending, dict):
            return None

        np = _norm_text(prompt)
        words = np.split()
        if not words or len(words) > 6:
            return None

        # Defer to LLM if user is changing filters, resetting, switching to table/list, or changing metrics
        complex_markers = (
            "پاک", "همه", "حذف", "لیست", "جدول", "بیشتر", "کمتر", "فقط", "مرتب",
            "تعداد", "مجموع", "میانگین", "کمینه", "بیشینه",
            "reset", "clear", "all", "table", "list", "only", "where", "sort",
            "count", "sum", "avg", "average", "min", "max", ">", "<", "=",
        )
        if any(m in np for m in complex_markers):
            return None

        cols = table_meta.get("column_meta") or []
        matched = [c for c in cols if _prompt_mentions_column(prompt, c)]
        if len(matched) != 1:
            return None

        lbl_meta = matched[0]
        col_lookup = {c["name"].lower(): c for c in cols}
        ctype = _normalize_chart_type(pending.get("type") or "bar")
        agg = str(pending.get("aggregation") or "count").lower()
        val_req = str(pending.get("value_column") or "*").strip()
        val_meta = col_lookup.get(val_req.lower()) if val_req and val_req != "*" else None
        val_col = val_meta["name"] if val_meta else "*"

        ctype_fa = CHART_TYPE_LABELS_FA.get(ctype, "نمودار")
        ctype_en = CHART_TYPE_LABELS_EN.get(ctype, "chart")
        metric_fa = _format_metric_label(agg, val_meta, "fa")
        metric_en = _format_metric_label(agg, val_meta, "en")

        chart_cfg = {
            "enabled": True,
            "type": ctype,
            "label_column": lbl_meta["name"],
            "value_column": val_col,
            "aggregation": agg,
            "extra_column": str(pending.get("extra_column") or ""),
            "sort_by": str(pending.get("sort_by") or "value_desc"),
            "title": (
                f"{metric_fa} بر اساس {lbl_meta['label_fa']}"
                if lang == "fa"
                else f"{metric_en} by {lbl_meta['label_en']}"
            ),
        }
        return {
            "view": "chart",
            "filters_action": "keep",
            "chart_config": chart_cfg,
            "answer": (
                f"{ctype_fa} بر اساس {lbl_meta['label_fa']} و {metric_fa} نمایش داده می‌شود."
                if lang == "fa"
                else f"Showing {ctype_en} of {metric_en} grouped by {lbl_meta['label_en']}."
            ),
        }

    def _execute_resolved_plan(
        self,
        *,
        resolved_plan: dict,
        payload: dict,
        table_meta: dict,
        tname: str,
        valid_tables: list[str],
        lang: str,
        cur_filters: list[dict],
        cur_chart_cfg: dict,
        cur_view: str,
        cur_sort_by: str,
        cur_sort_dir: str,
        cur_vis_cols: list[str],
        steps: list[dict],
        t_start: float,
        reason_label: str,
    ) -> dict:
        col_lookup = {c["name"].lower(): c for c in table_meta["column_meta"]}
        f_action = str(resolved_plan.get("filters_action") or "keep").lower()
        cleaned_new = self._clean_plan_filters(resolved_plan.get("filters"), col_lookup, lang)
        final_filters = self._merge_filters(cur_filters, f_action, cleaned_new)

        view = "chart" if str(resolved_plan.get("view") or cur_view).lower() == "chart" else "report"
        plan_chart = resolved_plan.get("chart_config")
        if isinstance(plan_chart, dict) and plan_chart:
            merged_chart = dict(cur_chart_cfg) if isinstance(cur_chart_cfg, dict) else {}
            for k, v in plan_chart.items():
                if v is not None and v != "":
                    merged_chart[k] = v
                elif k == "extra_column" and v == "":
                    merged_chart[k] = ""
            merged_chart["enabled"] = bool(plan_chart.get("enabled", True))
            if merged_chart.get("type"):
                merged_chart["type"] = _normalize_chart_type(merged_chart["type"])
            if view == "chart":
                merged_chart["enabled"] = True
        else:
            merged_chart = dict(cur_chart_cfg) if isinstance(cur_chart_cfg, dict) else {}
            if view == "chart" and not merged_chart.get("enabled"):
                merged_chart["enabled"] = True

        sort_by = str(resolved_plan.get("sort_by") or "").strip()
        if not sort_by or sort_by.lower() not in col_lookup:
            sort_by = cur_sort_by
        sort_dir = str(resolved_plan.get("sort_dir") or cur_sort_dir or "asc").lower()
        vis_cols = (
            resolved_plan.get("visible_columns")
            if isinstance(resolved_plan.get("visible_columns"), list) and resolved_plan.get("visible_columns")
            else cur_vis_cols
        )

        steps.append({"phase": "ambiguity", "label": reason_label, "status": "ok"})
        report_result = self.run_report_query(
            {
                "table": tname,
                "lang": lang,
                "filters": final_filters,
                "sort_by": sort_by,
                "sort_dir": sort_dir,
                "visible_columns": vis_cols,
                "page": 1,
                "page_size": int(payload.get("page_size") or 15),
                "chart_config": merged_chart if (view == "chart" or merged_chart.get("enabled")) else None,
            }
        )
        steps.append(
            {
                "phase": "sql",
                "label": f"Verified query on {tname} ({report_result.get('total_rows', 0)} matching rows)",
                "latency_s": report_result.get("latency_s", 0),
                "status": "ok",
            }
        )
        if report_result.get("chart"):
            ch = report_result["chart"]
            steps.append(
                {
                    "phase": "chart",
                    "label": f"Rendered {ch.get('type')} chart ({len(ch.get('labels') or [])} groups)",
                    "status": "ok",
                }
            )

        assumptions = ["Resolved from user clarification"]
        if sort_by:
            assumptions.append(f"Sorted by {sort_by} {sort_dir.upper()}")
        applied_filter_labels = [f.get("label", "") for f in (report_result.get("filters") or []) if f.get("enabled", True)]

        report_result["view"] = view if (view == "chart" and report_result.get("chart")) else "report"
        report_result["chart_config"] = (
            merged_chart if (view == "chart" or merged_chart.get("enabled")) else (cur_chart_cfg if cur_chart_cfg.get("enabled") else None)
        )
        report_result["needs_clarification"] = False
        report_result["clarification"] = None
        report_result["ai_answer"] = str(resolved_plan.get("answer") or "").strip() or (
            "گزارش بر اساس انتخاب شما به‌روزرسانی شد." if lang == "fa" else "Report updated from your selection."
        )
        report_result["ai_action"] = "report_update"
        report_result["ai_latency_s"] = round(time.time() - t_start, 2)
        report_result["llm_latency_s"] = 0.0
        report_result["attribution"] = self._build_attribution(
            status="verified",
            verified=True,
            tables_used=self._tables_in_sql(report_result.get("sql") or "", valid_tables, tname),
            row_count=report_result.get("total_rows"),
            sql_executed=report_result.get("sql") or "",
            chart_sql=report_result.get("chart_sql") or "",
            sql_repaired=False,
            filters_applied=applied_filter_labels,
            assumptions=assumptions,
            steps=steps,
        )
        return report_result

    def _detect_report_ambiguity(
        self,
        prompt: str,
        table_meta: dict,
        samples: dict[str, list],
        cur_chart_cfg: dict,
        lang: str,
    ) -> dict | None:
        """
        Deterministic guard for clearly underspecified report commands so the agent asks
        schema-grounded clarifying questions instead of guessing blindly.
        Returns a clarification payload or None when the command is specific enough.
        """
        p = prompt.strip()
        pl = p.lower()
        cols = table_meta.get("column_meta") or []
        if not cols:
            return None

        # Check if user explicitly referenced any column name or Persian/English label
        mentioned_cols = [c for c in cols if _prompt_mentions_column(prompt, c)]

        non_id_cat = [c for c in cols if not c["is_numeric"] and not _is_identifier_column(c) and not _is_date_column(c)]
        non_id_text = [c for c in cols if not c["is_numeric"] and not _is_identifier_column(c)]
        cat_cols = non_id_cat or non_id_text or [c for c in cols if not c["is_numeric"]]
        num_cols = [
            c for c in cols
            if c["is_numeric"] and not _is_identifier_column(c)
        ] or [c for c in cols if c["is_numeric"] and c["name"].upper() != "ID"]
        status_col = next((c for c in cols if "status" in c["name"].lower()), None)

        # Case 1: User says "filter/sort by name" when both ENGLISH_NAME and PERSIAN_NAME exist
        en_name_col = next((c for c in cols if c["name"].upper() == "ENGLISH_NAME"), None)
        fa_name_col = next((c for c in cols if c["name"].upper() == "PERSIAN_NAME"), None)
        if en_name_col and fa_name_col:
            asks_generic_name = (
                bool(re.search(r"\bname\b", pl)) and not any(k in pl for k in ("english", "persian", "farsi"))
            ) or (
                ("نام" in p) and not any(k in p for k in ("انگلیسی", "فارسی"))
            )
            if asks_generic_name and any(k in pl for k in ("filter", "search", "empty", "null", "sort", "group", "chart", "فیلتر", "جستجو", "مرتب", "نمودار", "خالی", "تهی")):
                if lang == "fa":
                    return {
                        "original_prompt": prompt,
                        "question": "این جدول دو ستون «نام انگلیسی» و «نام فارسی» دارد. کدام ستون مدنظر شماست؟",
                        "reason": "هر دو ستون نام انگلیسی و نام فارسی در جدول وجود دارند.",
                        "options": [
                            {
                                "label": "فیلتر بر اساس نام فارسی (غیرتهی)",
                                "prompt": "آنهایی که نام فارسی دارند را بصورت لیست نمایش بده",
                                "resolved_plan": {
                                    "view": "report",
                                    "filters_action": "replace",
                                    "filters": [{"column": fa_name_col["name"], "op": "is_not_null", "value": None, "label": "نام فارسی تهی نباشد"}],
                                    "answer": "ردیف‌هایی که نام فارسی دارند نمایش داده شدند.",
                                },
                            },
                            {
                                "label": "فیلتر بر اساس نام انگلیسی (غیرتهی)",
                                "prompt": "آنهایی که نام انگلیسی دارند را بصورت لیست نمایش بده",
                                "resolved_plan": {
                                    "view": "report",
                                    "filters_action": "replace",
                                    "filters": [{"column": en_name_col["name"], "op": "is_not_null", "value": None, "label": "نام انگلیسی تهی نباشد"}],
                                    "answer": "ردیف‌هایی که نام انگلیسی دارند نمایش داده شدند.",
                                },
                            },
                            {
                                "label": "مرتب‌سازی بر اساس نام فارسی",
                                "prompt": "ردیف‌ها را بر اساس نام فارسی مرتب کن",
                                "resolved_plan": {
                                    "view": "report",
                                    "filters_action": "keep",
                                    "sort_by": fa_name_col["name"],
                                    "sort_dir": "asc",
                                    "answer": "ردیف‌ها بر اساس نام فارسی مرتب شدند.",
                                },
                            },
                        ],
                    }
                return {
                    "original_prompt": prompt,
                    "question": "This table has both English Name and Persian Name columns. Which one would you like to use?",
                    "reason": "Multiple name columns matched your request (ENGLISH_NAME, PERSIAN_NAME).",
                    "options": [
                        {
                            "label": "Use Persian Name (non-empty)",
                            "prompt": "Show rows where PERSIAN_NAME is not empty as a list",
                            "resolved_plan": {
                                "view": "report",
                                "filters_action": "replace",
                                "filters": [{"column": fa_name_col["name"], "op": "is_not_null", "value": None, "label": "Persian Name is not empty"}],
                                "answer": "Showing rows where Persian Name is not empty.",
                            },
                        },
                        {
                            "label": "Use English Name (non-empty)",
                            "prompt": "Show rows where ENGLISH_NAME is not empty as a list",
                            "resolved_plan": {
                                "view": "report",
                                "filters_action": "replace",
                                "filters": [{"column": en_name_col["name"], "op": "is_not_null", "value": None, "label": "English Name is not empty"}],
                                "answer": "Showing rows where English Name is not empty.",
                            },
                        },
                        {
                            "label": "Sort by English Name",
                            "prompt": "Sort rows ascending by ENGLISH_NAME",
                            "resolved_plan": {
                                "view": "report",
                                "filters_action": "keep",
                                "sort_by": en_name_col["name"],
                                "sort_dir": "asc",
                                "answer": "Sorted rows ascending by English Name.",
                            },
                        },
                    ],
                }

        # Case 2: Generic "filter by status" / "فیلتر وضعیت" without specifying WHICH status value
        if status_col and status_col["name"] in samples:
            vals = [str(v) for v in samples[status_col["name"]][:4]]
            asks_status = ("status" in pl or "وضعیت" in p) and any(k in pl for k in ("filter", "only", "show", "فیلتر", "فقط", "نشان", "نمایش"))
            mentions_val = any(v.lower() in pl for v in vals)
            asks_chart_or_group = any(k in pl for k in ("chart", "pie", "bar", "line", "doughnut", "group", "count", "نمودار", "گروه", "تعداد"))
            if asks_status and not mentions_val and not asks_chart_or_group and len(vals) >= 2:
                if lang == "fa":
                    opts = [
                        {
                            "label": f"وضعیت = {v}",
                            "prompt": f"فقط ردیف‌هایی که وضعیت آنها {v} است را نمایش بده",
                            "resolved_plan": {
                                "view": "report",
                                "filters_action": "replace",
                                "filters": [{"column": status_col["name"], "op": "eq", "value": v, "label": f"{status_col['label_fa']} = {v}"}],
                                "answer": f"فیلتر {status_col['label_fa']} = {v} اعمال شد.",
                            },
                        }
                        for v in vals[:3]
                    ]
                    opts.append(
                        {
                            "label": "نمودار دایره‌ای بر اساس وضعیت",
                            "prompt": "تعداد ردیف‌ها را بر اساس وضعیت بصورت نمودار دایره‌ای نمایش بده",
                            "resolved_plan": {
                                "view": "chart",
                                "filters_action": "keep",
                                "chart_config": {
                                    "enabled": True,
                                    "type": "pie",
                                    "label_column": status_col["name"],
                                    "value_column": "*",
                                    "aggregation": "count",
                                    "title": f"تعداد بر اساس {status_col['label_fa']}",
                                },
                                "answer": f"نمودار دایره‌ای تعداد ردیف‌ها بر اساس {status_col['label_fa']} نمایش داده می‌شود.",
                            },
                        }
                    )
                    return {
                        "original_prompt": prompt,
                        "question": f"کدام مقدار از ستون «{status_col['label_fa']}» را می‌خواهید فیلتر کنید؟",
                        "reason": f"مقادیر موجود در دیتابیس: {', '.join(vals)}",
                        "options": opts,
                    }
                opts = [
                    {
                        "label": f"Status = {v}",
                        "prompt": f"Filter rows where {status_col['name']} equals {v}",
                        "resolved_plan": {
                            "view": "report",
                            "filters_action": "replace",
                            "filters": [{"column": status_col["name"], "op": "eq", "value": v, "label": f"{status_col['label_en']} = {v}"}],
                            "answer": f"Filtered where {status_col['label_en']} = {v}.",
                        },
                    }
                    for v in vals[:3]
                ]
                opts.append(
                    {
                        "label": "Pie chart by Status",
                        "prompt": f"Show a pie chart of row count grouped by {status_col['name']}",
                        "resolved_plan": {
                            "view": "chart",
                            "filters_action": "keep",
                            "chart_config": {
                                "enabled": True,
                                "type": "pie",
                                "label_column": status_col["name"],
                                "value_column": "*",
                                "aggregation": "count",
                                "title": f"Count by {status_col['label_en']}",
                            },
                            "answer": f"Showing pie chart of row count grouped by {status_col['label_en']}.",
                        },
                    }
                )
                return {
                    "original_prompt": prompt,
                    "question": f"Which {status_col['label_en']} value would you like to filter on?",
                    "reason": f"Available values in {table_meta['name']}: {', '.join(vals)}",
                    "options": opts,
                }

        # Case 3: Bare / underspecified chart request with no prior chart and no column mentioned
        bare_chart = bool(
            re.fullmatch(
                r"(?:show\s+)?(?:a\s+|me\s+a\s+)?(?:(?:pie|bar|line|doughnut|donut)\s+)?(?:chart|graph|plot|visualize|visualization)(?:\s+please)?[.?!]?",
                pl,
            )
            or re.fullmatch(
                r"(?:نمایش\s+|یک\s+)?نمودار(?:\s+(?:دایره‌ای|دایره\s+ای|میله‌ای|میله\s+ای|خطی|دونات))?(?:\s+بکش|\s+نشان\s+بده|\s+نمایش\s+بده)?[.؟!]?",
                p,
            )
        )
        if bare_chart and not cur_chart_cfg.get("enabled") and not mentioned_cols:
            c1 = cat_cols[0] if cat_cols else cols[0]
            c2 = cat_cols[1] if len(cat_cols) > 1 else c1
            n1 = num_cols[0] if num_cols else None
            req_type = "pie" if any(k in _norm_text(p) for k in ("pie", "دایره")) else (
                "line" if any(k in _norm_text(p) for k in ("line", "خطی")) else (
                    "doughnut" if any(k in _norm_text(p) for k in ("doughnut", "donut", "دونات")) else "bar"
                )
            )
            if lang == "fa":
                t1 = req_type if req_type != "bar" else "pie"
                t2 = req_type if req_type != "pie" else "bar"
                opts = [
                    {
                        "label": f"{CHART_TYPE_LABELS_FA.get(t1, 'نمودار')} بر اساس {c1['label_fa']}",
                        "prompt": f"تعداد ردیف‌ها را بر اساس {c1['label_fa']} بصورت {CHART_TYPE_LABELS_FA.get(t1, 'نمودار')} نمایش بده",
                        "resolved_plan": {
                            "view": "chart",
                            "filters_action": "keep",
                            "chart_config": {"enabled": True, "type": t1, "label_column": c1["name"], "value_column": "*", "aggregation": "count", "title": f"تعداد بر اساس {c1['label_fa']}"},
                            "answer": f"{CHART_TYPE_LABELS_FA.get(t1, 'نمودار')} بر اساس {c1['label_fa']} نمایش داده می‌شود.",
                        },
                    },
                    {
                        "label": f"{CHART_TYPE_LABELS_FA.get(t2, 'نمودار')} بر اساس {c2['label_fa']}",
                        "prompt": f"تعداد ردیف‌ها را بر اساس {c2['label_fa']} بصورت {CHART_TYPE_LABELS_FA.get(t2, 'نمودار')} نمایش بده",
                        "resolved_plan": {
                            "view": "chart",
                            "filters_action": "keep",
                            "chart_config": {"enabled": True, "type": t2, "label_column": c2["name"], "value_column": "*", "aggregation": "count", "title": f"تعداد بر اساس {c2['label_fa']}"},
                            "answer": f"{CHART_TYPE_LABELS_FA.get(t2, 'نمودار')} بر اساس {c2['label_fa']} نمایش داده می‌شود.",
                        },
                    },
                ]
                if n1:
                    opts.append(
                        {
                            "label": f"مجموع {n1['label_fa']} بر اساس {c1['label_fa']}",
                            "prompt": f"مجموع {n1['label_fa']} را بر اساس {c1['label_fa']} بصورت {CHART_TYPE_LABELS_FA.get(req_type, 'نمودار میله‌ای')} نمایش بده",
                            "resolved_plan": {
                                "view": "chart",
                                "filters_action": "keep",
                                "chart_config": {"enabled": True, "type": req_type, "label_column": c1["name"], "value_column": n1["name"], "aggregation": "sum", "title": f"مجموع {n1['label_fa']} بر اساس {c1['label_fa']}"},
                                "answer": f"{CHART_TYPE_LABELS_FA.get(req_type, 'نمودار میله‌ای')} مجموع {n1['label_fa']} بر اساس {c1['label_fa']} نمایش داده می‌شود.",
                            },
                        }
                    )
                return {
                    "kind": "chart_grouping",
                    "original_prompt": prompt,
                    "question": f"نمودار جدول {table_meta['name']} بر اساس کدام ستون و معیار رسم شود؟",
                    "reason": "ستون دسته‌بندی یا معیار عددی در درخواست مشخص نشده است.",
                    "pending_chart": {"enabled": True, "type": req_type, "value_column": "*", "aggregation": "count"},
                    "options": opts,
                }
            t1 = req_type if req_type != "bar" else "pie"
            t2 = req_type if req_type != "pie" else "bar"
            opts = [
                {
                    "label": f"{CHART_TYPE_LABELS_EN.get(t1, 'Chart').title()}: count by {c1['label_en']}",
                    "prompt": f"Show a {CHART_TYPE_LABELS_EN.get(t1, 'chart')} of row count grouped by {c1['name']}",
                    "resolved_plan": {
                        "view": "chart",
                        "filters_action": "keep",
                        "chart_config": {"enabled": True, "type": t1, "label_column": c1["name"], "value_column": "*", "aggregation": "count", "title": f"Count by {c1['label_en']}"},
                        "answer": f"Showing {CHART_TYPE_LABELS_EN.get(t1, 'chart')} of row count grouped by {c1['label_en']}.",
                    },
                },
                {
                    "label": f"{CHART_TYPE_LABELS_EN.get(t2, 'Chart').title()}: count by {c2['label_en']}",
                    "prompt": f"Show a {CHART_TYPE_LABELS_EN.get(t2, 'chart')} of row count grouped by {c2['name']}",
                    "resolved_plan": {
                        "view": "chart",
                        "filters_action": "keep",
                        "chart_config": {"enabled": True, "type": t2, "label_column": c2["name"], "value_column": "*", "aggregation": "count", "title": f"Count by {c2['label_en']}"},
                        "answer": f"Showing {CHART_TYPE_LABELS_EN.get(t2, 'chart')} of row count grouped by {c2['label_en']}.",
                    },
                },
            ]
            if n1:
                opts.append(
                    {
                        "label": f"{CHART_TYPE_LABELS_EN.get(req_type, 'Bar chart').title()}: sum of {n1['label_en']} by {c1['label_en']}",
                        "prompt": f"Show a {CHART_TYPE_LABELS_EN.get(req_type, 'bar chart')} of sum of {n1['name']} grouped by {c1['name']}",
                        "resolved_plan": {
                            "view": "chart",
                            "filters_action": "keep",
                            "chart_config": {"enabled": True, "type": req_type, "label_column": c1["name"], "value_column": n1["name"], "aggregation": "sum", "title": f"Sum of {n1['label_en']} by {c1['label_en']}"},
                            "answer": f"Showing {CHART_TYPE_LABELS_EN.get(req_type, 'bar chart')} of sum of {n1['label_en']} grouped by {c1['label_en']}.",
                        },
                    }
                )
            return {
                "kind": "chart_grouping",
                "original_prompt": prompt,
                "question": f"Which column and metric should the {table_meta['name']} chart visualize?",
                "reason": "No grouping dimension or numeric metric was specified.",
                "pending_chart": {"enabled": True, "type": req_type, "value_column": "*", "aggregation": "count"},
                "options": opts,
            }

        # Case 4: Generic "top / highest / best / بیشترین" with multiple numeric metrics and none named
        bare_top = (
            bool(re.search(r"\b(top|highest|largest|best|rank|sort)\b", pl))
            or any(k in p for k in ("بیشترین", "برترین", "بالاترین", "مرتب"))
        )
        if bare_top and not mentioned_cols and len(num_cols) >= 2 and not any(k in pl for k in ("all", "clear", "reset", "همه", "پاک")):
            if lang == "fa":
                opts = [
                    {
                        "label": f"برترین‌ها بر اساس {nc['label_fa']}",
                        "prompt": f"ردیف‌ها را بر اساس {nc['label_fa']} بصورت نزولی مرتب کن",
                        "resolved_plan": {
                            "view": "report",
                            "filters_action": "keep",
                            "sort_by": nc["name"],
                            "sort_dir": "desc",
                            "answer": f"ردیف‌ها بر اساس {nc['label_fa']} بصورت نزولی مرتب شدند.",
                        },
                    }
                    for nc in num_cols[:3]
                ]
                return {
                    "original_prompt": prompt,
                    "question": "رتبه‌بندی بر اساس کدام ستون عددی انجام شود؟",
                    "reason": f"چند ستون عددی در {table_meta['name']} وجود دارد.",
                    "options": opts,
                }
            opts = [
                {
                    "label": f"Rank by {nc['label_en']} (highest first)",
                    "prompt": f"Sort {table_meta['name']} descending by {nc['name']}",
                    "resolved_plan": {
                        "view": "report",
                        "filters_action": "keep",
                        "sort_by": nc["name"],
                        "sort_dir": "desc",
                        "answer": f"Sorted {table_meta['name']} descending by {nc['label_en']}.",
                    },
                }
                for nc in num_cols[:3]
            ]
            return {
                "original_prompt": prompt,
                "question": f"Which metric in {table_meta['name']} should I rank by?",
                "reason": f"Multiple numeric columns exist ({', '.join(c['name'] for c in num_cols[:4])}).",
                "options": opts,
            }

        return None

    def _detect_chat_ambiguity(self, prompt: str, valid_tables: list[str], history: list, lang: str) -> dict | None:
        if history or len(valid_tables) < 2:
            return None
        p = prompt.strip()
        pl = p.lower()
        mentions_table = any(t.lower() in pl for t in valid_tables)
        if mentions_table:
            return None
        # Catch super-generic multi-table prompts like "show top records" / "how many rows" / "show summary"
        generic = bool(
            re.fullmatch(
                r"(?:show\s+)?(?:me\s+)?(?:the\s+)?(?:top\s+\d*\s*)?(?:records|rows|data|summary|stats|count|report|chart|everything|overview)[.?!]?",
                pl,
            )
            or re.fullmatch(r"(?:نمایش\s+)?(?:آمار|گزارش|خلاصه|تعداد\s+ردیف(?:‌ها)?|برترین(?:‌ها)?|نمودار)[.؟!]?", p)
        )
        if not generic:
            return None
        if lang == "fa":
            return {
                "original_prompt": prompt,
                "question": "کدام جدول از پایگاه داده مدنظر شماست؟",
                "reason": f"چند جدول فعال وجود دارد: {', '.join(valid_tables[:5])}",
                "options": [
                    {"label": f"خلاصه و تعداد ردیف‌های {t}", "prompt": f"تعداد ردیف‌ها و خلاصه داده‌های جدول {t} را نشان بده"}
                    for t in valid_tables[:4]
                ],
            }
        return {
            "original_prompt": prompt,
            "question": "Which table in the active database would you like to query?",
            "reason": f"Multiple tables are available: {', '.join(valid_tables[:5])}",
            "options": [
                {"label": f"Analyze {t} (row count & breakdown)", "prompt": f"Show total row count and a summary breakdown for table {t}"}
                for t in valid_tables[:4]
            ],
        }

    def handle_report_ai_search(self, payload: dict) -> dict:
        """
        Natural-language "Search with AI" for the Interactive Report.
        Translates Persian or English commands into structured Interactive Report actions:
          - Filter chips (add / replace / clear / keep)
          - View mode (`report` vs `chart`)
          - Chart config (all 9 types, label_column, value_column, aggregation, extra_column, title)
          - Sorting & visible columns
          - Interactive clarification (`action: "clarify"`) when a prompt is genuinely ambiguous
          - Optional cross-table `custom_sql` fallback with 1-shot SQL self-repair
          - Deterministic `attribution` provenance metadata on every response
        """
        t_start = time.time()
        prompt = (payload.get("prompt") or "").strip()
        if not prompt:
            raise ValueError("Search prompt is required.")

        lang = (payload.get("lang") or ("fa" if _has_persian(prompt) else "en")).lower()
        is_oracle = self.oracle_conn is not None
        table_meta = self._resolve_table(payload.get("table"))
        tname = table_meta["name"]
        dialect, schema_ddl, valid_tables = self._active_dialect_and_schema()

        cur_filters = payload.get("filters") or []
        cur_chart_cfg = payload.get("chart_config") or {}
        cur_view = payload.get("view") or "report"
        cur_sort_by = payload.get("sort_by") or ""
        cur_sort_dir = payload.get("sort_dir") or "asc"
        cur_vis_cols = payload.get("visible_columns") or [c["name"] for c in table_meta["column_meta"]]
        clar_ctx = payload.get("clarification_context") or None
        force_execute = bool(payload.get("force_execute", False))
        resolved_plan = payload.get("resolved_plan") if isinstance(payload.get("resolved_plan"), dict) else None

        steps = []
        samples = self._sample_column_values(table_meta, is_oracle)
        steps.append(
            {
                "phase": "schema",
                "label": f"Inspected {tname} ({len(table_meta['column_meta'])} columns, {len(samples)} sampled)",
                "status": "ok",
            }
        )

        # Fast-path 1: User clicked a structured clarification option carrying an exact resolved_plan (0 LLM calls)
        if resolved_plan:
            return self._execute_resolved_plan(
                resolved_plan=resolved_plan,
                payload=payload,
                table_meta=table_meta,
                tname=tname,
                valid_tables=valid_tables,
                lang=lang,
                cur_filters=cur_filters,
                cur_chart_cfg=cur_chart_cfg,
                cur_view=cur_view,
                cur_sort_by=cur_sort_by,
                cur_sort_dir=cur_sort_dir,
                cur_vis_cols=cur_vis_cols,
                steps=steps,
                t_start=t_start,
                reason_label=f"Applied selected clarification directly (no extra LLM call): {prompt[:60]}",
            )

        # Fast-path 2: User answered a chart-grouping clarification by typing a concise column name (0 LLM calls)
        if clar_ctx and isinstance(clar_ctx, dict):
            freeform_plan = self._try_freeform_chart_clarification(prompt, clar_ctx, table_meta, lang)
            if freeform_plan:
                return self._execute_resolved_plan(
                    resolved_plan=freeform_plan,
                    payload=payload,
                    table_meta=table_meta,
                    tname=tname,
                    valid_tables=valid_tables,
                    lang=lang,
                    cur_filters=cur_filters,
                    cur_chart_cfg=cur_chart_cfg,
                    cur_view=cur_view,
                    cur_sort_by=cur_sort_by,
                    cur_sort_dir=cur_sort_dir,
                    cur_vis_cols=cur_vis_cols,
                    steps=steps,
                    t_start=t_start,
                    reason_label=f"Matched grouping column from user reply (no extra LLM call): {prompt[:60]}",
                )

        # Deterministic pre-LLM ambiguity guard (skipped if user is already answering a clarification or force_execute=True)
        if not clar_ctx and not force_execute:
            amb = self._detect_report_ambiguity(prompt, table_meta, samples, cur_chart_cfg, lang)
            if amb:
                steps.append({"phase": "ambiguity", "label": amb["reason"], "status": "warn"})
                cur_state = self.run_report_query(
                    {
                        "table": tname,
                        "lang": lang,
                        "filters": cur_filters,
                        "sort_by": cur_sort_by,
                        "sort_dir": cur_sort_dir,
                        "visible_columns": cur_vis_cols,
                        "page": 1,
                        "page_size": int(payload.get("page_size") or 15),
                        "chart_config": cur_chart_cfg if cur_chart_cfg.get("enabled") else None,
                    }
                )
                cur_state["view"] = cur_view if (cur_view == "chart" and cur_state.get("chart")) else "report"
                cur_state["chart_config"] = cur_chart_cfg if cur_chart_cfg.get("enabled") else None
                cur_state["needs_clarification"] = True
                cur_state["clarification"] = amb
                cur_state["ai_action"] = "clarify"
                cur_state["ai_answer"] = amb["question"]
                cur_state["ai_latency_s"] = round(time.time() - t_start, 2)
                cur_state["llm_latency_s"] = 0.0
                cur_state["attribution"] = self._build_attribution(
                    status="clarification_needed",
                    verified=False,
                    tables_used=[tname],
                    row_count=cur_state.get("total_rows"),
                    sql_executed=cur_state.get("sql") or "",
                    filters_applied=[f.get("label", "") for f in cur_filters if f.get("enabled", True)],
                    steps=steps,
                )
                return cur_state

        cols_desc = []
        for c in table_meta["column_meta"]:
            entry = {
                "name": c["name"],
                "label_en": c["label_en"],
                "label_fa": c["label_fa"],
                "type": c["type"],
                "is_numeric": c["is_numeric"],
            }
            if c["name"] in samples:
                entry["sample_values"] = samples[c["name"]]
            cols_desc.append(entry)

        system_prompt = f"""You control an Interactive Database Report UI (like Oracle APEX Interactive Report with Search with AI).
Active table: {tname}
All tables in database: {valid_tables}
Active table columns (with English/Persian labels & sample values):
{json.dumps(cols_desc, ensure_ascii=False)}

Current report state:
{json.dumps({
    "view": cur_view,
    "filters": cur_filters,
    "sort_by": cur_sort_by,
    "sort_dir": cur_sort_dir,
    "visible_columns": cur_vis_cols,
    "chart_config": cur_chart_cfg,
}, ensure_ascii=False)}

Return ONLY a valid JSON object (no markdown, no explanation outside JSON) with this schema:
{{
  "action": "report_update" | "custom_sql" | "clarify",
  "view": "report" | "chart",
  "filters_action": "keep" | "replace" | "add" | "clear",
  "filters": [
    {{
      "column": "<exact column name from active table>",
      "op": "eq"|"neq"|"contains"|"not_contains"|"starts_with"|"gt"|"gte"|"lt"|"lte"|"is_null"|"is_not_null"|"in",
      "value": null or string or number or array,
      "label": "<short human-readable filter chip label in {'Persian' if lang == 'fa' else 'English'}>"
    }}
  ],
  "sort_by": "<exact column name or empty string to keep>",
  "sort_dir": "asc" | "desc",
  "visible_columns": null or ["<exact column names>"],
  "chart_config": null or {{
    "enabled": true,
    "type": "bar"|"horizontalBar"|"line"|"pie"|"doughnut"|"polarArea"|"radar"|"scatter"|"bubble",
    "label_column": "<exact column name>",
    "value_column": "*" or "<exact numeric column name>",
    "aggregation": "count"|"sum"|"avg"|"min"|"max"|"none",
    "extra_column": "" or "<optional second column to display alongside chart labels, e.g. PAGE_NUMBER>",
    "x_column": "" or "<numeric col for scatter/bubble>",
    "y_column": "" or "<numeric col for scatter/bubble>",
    "r_column": "" or "<numeric col for bubble size>",
    "sort_by": "value_desc"|"value_asc"|"label_asc"|"label_desc",
    "title": "<short chart title in {'Persian' if lang == 'fa' else 'English'}>"
  }},
  "custom_sql": "" or "<ONLY if the query requires joining OTHER tables not in {tname}; must be read-only {dialect}>",
  "assumptions": ["<short explicit assumption if any default was chosen, else empty list>"],
  "clarification": null or {{
    "question": "<concise clarifying question in {'Persian' if lang == 'fa' else 'English'}>",
    "reason": "<brief explanation of the ambiguity>",
    "options": [
      {{"label": "<short button label>", "prompt": "<complete unambiguous command to run if user clicks this option>"}}
    ]
  }},
  "answer": "<1 short sentence confirming what changed, or the clarifying question, in {'Persian' if lang == 'fa' else 'English'}>"
}}

Important rules:
1. Prefer "action": "report_update" whenever the question can be answered unambiguously on the active table "{tname}".
2. Use "action": "clarify" when the command is genuinely ambiguous (e.g., multiple columns or status values could match, or a chart's grouping dimension/axis was NOT specified). Provide 2 to 4 concrete clickable options grounded in the real columns/sample_values above. Do NOT ask for clarification when the command is clear!
3. NEVER silently guess an unmentioned identifier/code column (such as ORDER_CODE, ORDER_ID, PAGE_ID, USER_ID, USERNAME) or an equality-filtered column as chart_config.label_column! If the user specifies filters + a chart type (e.g. pie/bar chart) WITHOUT specifying which column to group by (no "by ..." / "بر اساس ..." / "به تفکیک ..."), return "action": "clarify", STILL populate the unambiguous "filters" and "filters_action" (so the filters are applied immediately), and ask which non-filtered categorical column to group the chart by.
4. If the user asks to filter rows and view as a list/table (e.g. "آنهایی که نام فارسی دارند را بصورت لیست نمایش بده" / "show rows with non-empty X as a list"), set "view": "report", "filters_action": "replace", and add the filter chip (e.g. op="is_not_null", label="نام فارسی تهی نباشد").
5. If the user asks to show a chart (pie/bar/line/doughnut/radar/polarArea/scatter/bubble) while filters are already active (e.g. "بصورت نمودار دایره ای نمایش بده و شماره صفحه را هم نمایش بده"), set "filters_action": "keep", "view": "chart", and populate "chart_config". When the user asks to ALSO show another column (e.g. page number / شماره صفحه) on a chart, set "extra_column" to that column name (e.g. "PAGE_NUMBER")!
6. If the user asks a short follow-up like "نمودار میله ای هم" / "as bar chart too" / "switch to doughnut", keep all existing filters ("filters_action": "keep") and preserve the previous chart's label_column/value_column/aggregation/extra_column while changing only "type".
7. If the user asks to reset/clear filters or show all rows, set "filters_action": "clear" and "view": "report".
8. Use EXACT column names and EXACT sample value spellings (e.g., "فعال", "غیرفعال", "Active", "Completed").
9. Output compact, strictly valid RFC-8259 JSON (no trailing commas, escape any inner quotes, no markdown fences).
"""

        if clar_ctx and isinstance(clar_ctx, dict) and clar_ctx.get("original_prompt"):
            active_f_note = (
                f"\nAlready-applied active filters (keep with filters_action='keep' unless user asks to change/clear them): "
                f"{json.dumps([f.get('label') or f.get('column') for f in cur_filters if f.get('enabled', True)], ensure_ascii=False)}"
                if cur_filters
                else ""
            )
            user_content = (
                f"Original ambiguous command: {clar_ctx.get('original_prompt')}\n"
                f"Clarification question asked: {clar_ctx.get('question', '')}\n"
                f"User's clarification answer: {prompt}{active_f_note}\n"
                "Now resolve and execute with action='report_update' or 'custom_sql' (do NOT ask for clarification again)."
            )
            steps.append({"phase": "ambiguity", "label": f"Applied user clarification: {prompt[:60]}", "status": "ok"})
        else:
            user_content = f"User command: {prompt}"
        if len(valid_tables) > 1:
            user_content += f"\n\nFull DB schema (only needed if cross-table custom_sql is required):\n{schema_ddl[:3500]}"

        msg, llm_dt = self._call_llm(
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
            temperature=0.0,
            max_tokens=1200,
            json_mode=True,
        )

        raw_plan_txt = msg.get("content") or ""
        try:
            plan = _extract_json_object(raw_plan_txt)
        except ValueError as parse_err:
            # 1-shot JSON repair fallback if the model still produced unparseable output
            repair_msg, repair_dt = self._call_llm(
                [
                    {
                        "role": "system",
                        "content": "Fix the malformed JSON below and return ONLY one compact, strictly valid JSON object with the exact same intent. No markdown or commentary.",
                    },
                    {
                        "role": "user",
                        "content": f"Parse error: {parse_err}\nMalformed output:\n{raw_plan_txt[:3000]}",
                    },
                ],
                temperature=0.0,
                max_tokens=1200,
                json_mode=True,
            )
            llm_dt += repair_dt
            plan = _extract_json_object(repair_msg.get("content") or "")
            steps.append({"phase": "repair", "label": "Auto-repaired malformed LLM JSON plan", "latency_s": round(repair_dt, 2), "status": "ok"})
        col_lookup = {c["name"].lower(): c for c in table_meta["column_meta"]}
        action = str(plan.get("action") or "report_update").lower()

        steps.append({"phase": "llm", "label": f"Planned '{action}' via {self.model}", "latency_s": round(llm_dt, 2), "status": "ok"})

        # Clean & merge filters before handling clarify so unambiguous filters are applied immediately
        f_action = str(plan.get("filters_action") or "keep").lower()
        cleaned_new = self._clean_plan_filters(plan.get("filters"), col_lookup, lang)
        final_filters = self._merge_filters(cur_filters, f_action, cleaned_new)
        filters_changed = (
            [(f.get("column"), f.get("op"), str(f.get("value"))) for f in cur_filters if f.get("enabled", True)]
            != [(f.get("column"), f.get("op"), str(f.get("value"))) for f in final_filters if f.get("enabled", True)]
        )

        # Handle LLM-initiated clarification cleanly while applying any unambiguous extracted filters
        if action == "clarify" and not force_execute and not clar_ctx:
            raw_clar = plan.get("clarification") if isinstance(plan.get("clarification"), dict) else {}
            q_txt = str(raw_clar.get("question") or plan.get("answer") or "").strip()
            opts = []
            for o in (raw_clar.get("options") or [])[:4]:
                if isinstance(o, dict) and o.get("label"):
                    opt_entry = {"label": str(o["label"]).strip(), "prompt": str(o.get("prompt") or o["label"]).strip()}
                    if isinstance(o.get("resolved_plan"), dict):
                        opt_entry["resolved_plan"] = o["resolved_plan"]
                    elif isinstance(o.get("chart_config"), dict):
                        opt_entry["resolved_plan"] = {
                            "view": "chart",
                            "filters_action": "keep",
                            "chart_config": o["chart_config"],
                        }
                    opts.append(opt_entry)
            if q_txt and opts:
                clar_obj = {
                    "original_prompt": prompt,
                    "question": q_txt,
                    "reason": str(raw_clar.get("reason") or "").strip(),
                    "options": opts,
                }
                self._enrich_llm_chart_clarification(
                    prompt=prompt,
                    plan=plan,
                    clar_obj=clar_obj,
                    table_meta=table_meta,
                    final_filters=final_filters,
                    lang=lang,
                )
                if filters_changed:
                    steps.append(
                        {
                            "phase": "filter",
                            "label": f"Applied {len(final_filters)} unambiguous filter(s) while awaiting clarification",
                            "status": "ok",
                        }
                    )
                steps.append({"phase": "ambiguity", "label": clar_obj["reason"] or "Requested user clarification", "status": "warn"})
                keep_prev_chart = bool(not filters_changed and cur_view == "chart" and cur_chart_cfg.get("enabled"))
                cur_state = self.run_report_query(
                    {
                        "table": tname,
                        "lang": lang,
                        "filters": final_filters,
                        "sort_by": cur_sort_by,
                        "sort_dir": cur_sort_dir,
                        "visible_columns": cur_vis_cols,
                        "page": 1,
                        "page_size": int(payload.get("page_size") or 15),
                        "chart_config": cur_chart_cfg if keep_prev_chart else None,
                    }
                )
                cur_state["view"] = "chart" if (keep_prev_chart and cur_state.get("chart")) else "report"
                cur_state["chart_config"] = cur_chart_cfg if keep_prev_chart else None
                cur_state["needs_clarification"] = True
                cur_state["clarification"] = clar_obj
                cur_state["ai_action"] = "clarify"
                cur_state["ai_answer"] = q_txt
                cur_state["ai_latency_s"] = round(time.time() - t_start, 2)
                cur_state["llm_latency_s"] = round(llm_dt, 2)
                cur_state["attribution"] = self._build_attribution(
                    status="clarification_needed",
                    verified=False,
                    tables_used=[tname],
                    row_count=cur_state.get("total_rows"),
                    sql_executed=cur_state.get("sql") or "",
                    filters_applied=[f.get("label", "") for f in (cur_state.get("filters") or []) if f.get("enabled", True)],
                    steps=steps,
                )
                return cur_state
            action = "report_update"

        view = "chart" if str(plan.get("view") or cur_view).lower() == "chart" else "report"

        # Merge chart config cleanly
        plan_chart = plan.get("chart_config")
        if isinstance(plan_chart, dict) and plan_chart:
            merged_chart = dict(cur_chart_cfg) if isinstance(cur_chart_cfg, dict) else {}
            for k, v in plan_chart.items():
                if v is not None and v != "":
                    merged_chart[k] = v
                elif k == "extra_column" and v == "" and "extra_column" not in merged_chart:
                    merged_chart[k] = ""
            merged_chart["enabled"] = bool(plan_chart.get("enabled", True))
            if merged_chart.get("type"):
                merged_chart["type"] = _normalize_chart_type(merged_chart["type"])
            if view == "chart":
                merged_chart["enabled"] = True
        else:
            merged_chart = dict(cur_chart_cfg) if isinstance(cur_chart_cfg, dict) else {}
            if view == "chart" and not merged_chart.get("enabled"):
                merged_chart["enabled"] = True

        sort_by = str(plan.get("sort_by") or "").strip()
        if not sort_by or sort_by.lower() not in col_lookup:
            sort_by = cur_sort_by
        sort_dir = str(plan.get("sort_dir") or cur_sort_dir or "asc").lower()
        vis_cols = plan.get("visible_columns") if isinstance(plan.get("visible_columns"), list) and plan.get("visible_columns") else cur_vis_cols

        custom_sql = _strip_sql_fences(plan.get("custom_sql") or "") if action == "custom_sql" else ""
        if custom_sql and not _is_readonly_select(custom_sql):
            custom_sql = ""

        # Post-plan deterministic chart-grouping ambiguity guard:
        # Never allow the LLM to silently default `label_column` to an unmentioned identifier
        # (e.g. ORDER_CODE / شماره سفارش), an equality-filtered column, or an arbitrary category
        # when multiple valid grouping columns exist. Apply the unambiguous filters immediately
        # and ask a crisp follow-up with instant-apply options!
        if view == "chart" and not force_execute and not clar_ctx and not custom_sql:
            tref = self._quote_table(tname)
            where_sql, where_params = self._build_where_clause(table_meta, final_filters, None, is_oracle)
            cnt_rows = self._run_select(f"SELECT COUNT(*) AS CNT FROM {tref}{where_sql}", params=where_params, max_rows=1)
            filtered_cnt = int(cnt_rows[0]["CNT"]) if cnt_rows else 0
            chart_amb = self._validate_chart_plan_ambiguity(
                prompt=prompt,
                table_meta=table_meta,
                cur_filters=cur_filters,
                final_filters=final_filters,
                merged_chart=merged_chart,
                cur_chart_cfg=cur_chart_cfg,
                where_sql=where_sql,
                params=where_params,
                filtered_rows_count=filtered_cnt,
                is_oracle=is_oracle,
                lang=lang,
            )
            if chart_amb:
                if filters_changed or final_filters:
                    steps.append(
                        {
                            "phase": "filter",
                            "label": f"Applied {len([f for f in final_filters if f.get('enabled', True)])} filter(s) ({filtered_cnt} matching rows)",
                            "status": "ok",
                        }
                    )
                steps.append({"phase": "ambiguity", "label": chart_amb["reason"], "status": "warn"})
                filtered_state = self.run_report_query(
                    {
                        "table": tname,
                        "lang": lang,
                        "filters": final_filters,
                        "sort_by": sort_by,
                        "sort_dir": sort_dir,
                        "visible_columns": vis_cols,
                        "page": 1,
                        "page_size": int(payload.get("page_size") or 15),
                        "chart_config": None,
                    }
                )
                filtered_state["view"] = "report"
                filtered_state["chart_config"] = None
                filtered_state["needs_clarification"] = True
                filtered_state["clarification"] = chart_amb
                filtered_state["ai_action"] = "clarify"
                filtered_state["ai_answer"] = chart_amb["question"]
                filtered_state["ai_latency_s"] = round(time.time() - t_start, 2)
                filtered_state["llm_latency_s"] = round(llm_dt, 2)
                filtered_state["attribution"] = self._build_attribution(
                    status="clarification_needed",
                    verified=False,
                    tables_used=[tname],
                    row_count=filtered_state.get("total_rows"),
                    sql_executed=filtered_state.get("sql") or "",
                    filters_applied=[f.get("label", "") for f in (filtered_state.get("filters") or []) if f.get("enabled", True)],
                    steps=steps,
                )
                return filtered_state

        sql_repaired = False
        query_payload = {
            "table": tname,
            "lang": lang,
            "filters": final_filters,
            "sort_by": sort_by,
            "sort_dir": sort_dir,
            "visible_columns": vis_cols,
            "page": 1,
            "page_size": int(payload.get("page_size") or 15),
            "chart_config": merged_chart if merged_chart.get("enabled") else None,
            "custom_sql": custom_sql,
        }
        try:
            report_result = self.run_report_query(query_payload)
        except Exception as exec_err:
            if custom_sql:
                # 1-shot SQL self-repair for cross-table custom_sql
                rep_prompt = (
                    f"The following {dialect} query failed with error: {exec_err}\n"
                    f"Failed SQL:\n{custom_sql}\n\nSchema:\n{schema_ddl[:3500]}\n"
                    "Return ONLY a corrected read-only SELECT query with no markdown fences and no semicolon."
                )
                rmsg, rdt = self._call_llm([{"role": "user", "content": rep_prompt}], temperature=0.0, max_tokens=300)
                repaired_sql = _strip_sql_fences(rmsg.get("content") or "")
                if repaired_sql and _is_readonly_select(repaired_sql):
                    query_payload["custom_sql"] = repaired_sql
                    report_result = self.run_report_query(query_payload)
                    sql_repaired = True
                    steps.append({"phase": "repair", "label": f"Auto-repaired SQL after DB error", "latency_s": round(rdt, 2), "status": "ok"})
                else:
                    raise
            else:
                raise

        steps.append(
            {
                "phase": "sql",
                "label": f"Verified query on {tname} ({report_result.get('total_rows', 0)} matching rows)",
                "latency_s": report_result.get("latency_s", 0),
                "status": "ok",
            }
        )
        if report_result.get("chart"):
            ch = report_result["chart"]
            steps.append(
                {
                    "phase": "chart",
                    "label": f"Rendered {ch.get('type')} chart ({len(ch.get('labels') or [])} groups)",
                    "status": "ok",
                }
            )

        assumptions = [str(a).strip() for a in (plan.get("assumptions") or []) if str(a).strip()][:4]
        if clar_ctx:
            assumptions.insert(0, "Resolved from user clarification")
        if sort_by and not any(sort_by.lower() in a.lower() for a in assumptions):
            assumptions.append(f"Sorted by {sort_by} {sort_dir.upper()}")

        applied_filter_labels = [f.get("label", "") for f in (report_result.get("filters") or []) if f.get("enabled", True)]
        report_result["view"] = view if (view == "chart" and report_result.get("chart")) else "report"
        report_result["chart_config"] = merged_chart if merged_chart.get("enabled") else (cur_chart_cfg if cur_chart_cfg.get("enabled") else None)
        report_result["needs_clarification"] = False
        report_result["clarification"] = None
        report_result["ai_answer"] = str(plan.get("answer") or "").strip()
        report_result["ai_action"] = action
        report_result["ai_latency_s"] = round(time.time() - t_start, 2)
        report_result["llm_latency_s"] = round(llm_dt, 2)
        report_result["attribution"] = self._build_attribution(
            status="repaired" if sql_repaired else "verified",
            verified=True,
            tables_used=self._tables_in_sql(report_result.get("sql") or "", valid_tables, tname),
            row_count=report_result.get("total_rows"),
            sql_executed=report_result.get("sql") or "",
            chart_sql=report_result.get("chart_sql") or "",
            sql_repaired=sql_repaired,
            filters_applied=applied_filter_labels,
            assumptions=assumptions,
            steps=steps,
        )
        return report_result

    # ------------------------------------------------------------------
    # LLM & RAG Helpers
    # ------------------------------------------------------------------
    def _call_llm(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        temperature: float = 0.1,
        max_tokens: int = 512,
        json_mode: bool = False,
    ) -> tuple[dict, float]:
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
            elif self.backend in ("vllm", "llamacpp"):
                payload["chat_template_kwargs"] = {"enable_thinking": False}
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        elif json_mode:
            payload["response_format"] = {"type": "json_object"}

        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.backend == "vllm" and self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        def _do_req(body_dict: dict) -> tuple[dict, float]:
            req = urllib.request.Request(
                f"{self.upstream_url}/v1/chat/completions",
                data=json.dumps(body_dict).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            t0 = time.time()
            with urllib.request.urlopen(req, timeout=180) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            return data, time.time() - t0

        try:
            data, dt = _do_req(payload)
        except urllib.error.HTTPError as e:
            if json_mode and e.code in (400, 422) and "response_format" in payload:
                fallback_payload = dict(payload)
                fallback_payload.pop("response_format", None)
                data, dt = _do_req(fallback_payload)
            else:
                raise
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
        tables = self._active_tables_meta()
        mode = self._active_db_mode()
        if mode == "oracle":
            db_meta = {
                "db_type": "oracle",
                "db_id": "oracle",
                "label": f"Oracle DB ({self.oracle_info['owner']}@{self.oracle_info['dsn']})",
                "label_fa": f"اوراکل ({self.oracle_info['owner']}@{self.oracle_info['dsn']})",
                "user": self.oracle_info["user"],
                "owner": self.oracle_info["owner"],
                "dsn": self.oracle_info["dsn"],
                "default_table": tables[0]["name"] if tables else "",
                "default_lang": "en",
                "tables": tables,
            }
        elif mode == "sqlite_file":
            db_meta = {
                "db_type": "sqlite_file",
                "db_id": "sqlite_file",
                "label": f"SQLite: {self.sqlite_file_info['label']}",
                "label_fa": f"دیتابیس: {self.sqlite_file_info['label']}",
                "path": self.sqlite_file_info["path"],
                "default_table": tables[0]["name"] if tables else "",
                "default_lang": "en",
                "tables": tables,
            }
        else:
            binfo = BUILTIN_DBS[self.active_builtin_id]
            db_meta = {
                "db_type": "builtin",
                "db_id": self.active_builtin_id,
                "label": binfo["label_en"],
                "label_fa": binfo["label_fa"],
                "default_table": binfo["default_table"],
                "default_lang": binfo["default_lang"],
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
            "builtin_databases": [
                {"id": k, "label_en": v["label_en"], "label_fa": v["label_fa"], "default_lang": v["default_lang"]}
                for k, v in BUILTIN_DBS.items()
            ],
            "rag_chunks": len(self.rag_chunks),
            "supported_charts": list(SUPPORTED_CHART_TYPES),
            "supported_filter_ops": list(SUPPORTED_FILTER_OPS),
        }

    def get_table_preview(self, table_name: str) -> dict:
        tmeta = self._resolve_table(table_name)
        tref = self._quote_table(tmeta["name"])
        if self.oracle_conn is not None:
            rows = self._run_select(f"SELECT * FROM {tref} FETCH FIRST 25 ROWS ONLY", max_rows=25)
        else:
            rows = self._run_select(f"SELECT * FROM {tref} LIMIT 25", max_rows=25)
        return {"table": tmeta["name"], "columns": tmeta["column_meta"], "rows": rows}

    def handle_chat(self, payload: dict) -> dict:
        mode = (payload.get("mode") or "sql").lower()
        if mode == "nl2sql":
            mode = "sql"
        prompt = (payload.get("prompt") or "").strip()
        history = payload.get("history") or []
        if not prompt:
            raise ValueError("Prompt is required.")

        t_start = time.time()
        lang = (payload.get("lang") or ("fa" if _has_persian(prompt) else "en")).lower()
        dialect, schema_ddl, valid_tables = self._active_dialect_and_schema()
        is_oracle = self.oracle_conn is not None

        if mode == "chat":
            msgs = [{"role": "system", "content": f"You are a concise, helpful SQL and Oracle Database assistant running on local {self.model}. Reply in the same language as the user (Persian or English)."}]
            for h in history[-6:]:
                if isinstance(h, dict) and h.get("role") in ("user", "assistant") and h.get("content"):
                    msgs.append({"role": h["role"], "content": str(h["content"])[:2000]})
            msgs.append({"role": "user", "content": prompt})
            msg, llm_dt = self._call_llm(msgs)
            return {
                "mode": "chat",
                "model": self.model,
                "answer": (msg.get("content") or "").strip(),
                "needs_clarification": False,
                "attribution": self._build_attribution(
                    status="chat",
                    verified=False,
                    steps=[{"phase": "llm", "label": f"Direct chat response via {self.model}", "latency_s": round(llm_dt, 2), "status": "ok"}],
                ),
                "latency_s": round(time.time() - t_start, 2),
            }

        if mode == "rag":
            hits = self._retrieve_rag(prompt, top_k=3)
            context = "\n\n".join(f"[Source: {h['source']}]\n{h['text']}" for h in hits)
            msg, llm_dt = self._call_llm(
                [
                    {"role": "system", "content": "Answer strictly using the retrieved documentation below and cite the source filename."},
                    {"role": "user", "content": f"Documentation:\n{context}\n\nQuestion: {prompt}"},
                ]
            )
            citations = [
                {"source": h.get("source", ""), "score": h.get("score", 0), "snippet": (h.get("text") or "")[:180]}
                for h in hits
            ]
            return {
                "mode": "rag",
                "model": self.model,
                "answer": (msg.get("content") or "").strip(),
                "sources": hits,
                "needs_clarification": False,
                "attribution": self._build_attribution(
                    status="rag_cited" if hits else "chat",
                    verified=bool(hits),
                    steps=[
                        {"phase": "rag", "label": f"Retrieved {len(hits)} document chunks", "status": "ok"},
                        {"phase": "llm", "label": f"Synthesized grounded answer via {self.model}", "latency_s": round(llm_dt, 2), "status": "ok"},
                    ],
                    citations=citations,
                ),
                "latency_s": round(time.time() - t_start, 2),
            }

        if mode == "sql":
            steps = []
            amb = self._detect_chat_ambiguity(prompt, valid_tables, history, lang)
            if amb:
                steps.append({"phase": "ambiguity", "label": amb["reason"], "status": "warn"})
                return {
                    "mode": "sql",
                    "model": self.model,
                    "db_type": self._active_db_mode(),
                    "answer": amb["question"],
                    "needs_clarification": True,
                    "clarification": amb,
                    "sql": "",
                    "rows": [],
                    "chart": None,
                    "attribution": self._build_attribution(
                        status="clarification_needed",
                        verified=False,
                        tables_used=valid_tables[:5],
                        steps=steps,
                    ),
                    "latency_s": round(time.time() - t_start, 2),
                }

            hist_ctx = ""
            if history:
                hist_lines = []
                for h in history[-4:]:
                    if isinstance(h, dict) and h.get("role") in ("user", "assistant") and h.get("content"):
                        hist_lines.append(f"{h['role'].upper()}: {str(h['content'])[:400]}")
                if hist_lines:
                    hist_ctx = "Recent conversation context:\n" + "\n".join(hist_lines) + "\n\n"

            sql_prompt = (
                f"Generate a single read-only SELECT query in {dialect} using ONLY the tables and columns below. "
                "Return ONLY raw SQL with no markdown fences, no trailing semicolon, and no explanation.\n\n"
                f"{schema_ddl}\n\n"
                f"{hist_ctx}Question: {prompt}"
            )
            msg, llm_dt = self._call_llm([{"role": "user", "content": sql_prompt}], temperature=0.0, max_tokens=256)
            sql = _strip_sql_fences(msg.get("content") or "")
            steps.append({"phase": "llm", "label": f"Generated {dialect.split()[0]} SQL", "latency_s": round(llm_dt, 2), "status": "ok"})

            rows, sql_error, sql_repaired = [], None, False
            t_sql = time.time()
            try:
                rows = self._run_select(sql, max_rows=100)
                steps.append({"phase": "sql", "label": f"Executed query ({len(rows)} rows)", "latency_s": round(time.time() - t_sql, 3), "status": "ok"})
            except Exception as e:
                first_err = str(e)
                steps.append({"phase": "sql", "label": f"Initial SQL failed: {first_err[:100]}", "status": "warn"})
                # 1-shot automatic SQL self-repair
                rep_prompt = (
                    f"The {dialect} query failed with database error:\n{first_err}\n\n"
                    f"Failed SQL:\n{sql}\n\nSchema:\n{schema_ddl}\n\n"
                    f"Original question: {prompt}\n"
                    "Return ONLY the corrected raw read-only SELECT query with no markdown fences and no trailing semicolon."
                )
                rmsg, rdt = self._call_llm([{"role": "user", "content": rep_prompt}], temperature=0.0, max_tokens=256)
                repaired_sql = _strip_sql_fences(rmsg.get("content") or "")
                try:
                    t_rep = time.time()
                    rows = self._run_select(repaired_sql, max_rows=100)
                    sql = repaired_sql
                    sql_repaired = True
                    steps.append({"phase": "repair", "label": f"Auto-repaired SQL succeeded ({len(rows)} rows)", "latency_s": round(rdt + (time.time() - t_rep), 2), "status": "ok"})
                except Exception as e2:
                    sql_error = str(e2)
                    steps.append({"phase": "repair", "label": f"Repair failed: {sql_error[:100]}", "status": "error"})

            if sql_error:
                answer = f"SQL error: {sql_error}"
                chart = None
            else:
                nar_prompt = (
                    f"Question: {prompt}\nSQL: {sql}\nRows (JSON): {json.dumps(rows[:30], ensure_ascii=False)}\n"
                    "Write a concise 1-2 sentence answer strictly grounded in these rows, in the same language as the Question."
                )
                nmsg, ndt = self._call_llm([{"role": "user", "content": nar_prompt}], max_tokens=200)
                answer = (nmsg.get("content") or "").strip()
                chart = _infer_chart(rows, prompt)
                steps.append({"phase": "llm", "label": "Grounded summary synthesized from DB rows", "latency_s": round(ndt, 2), "status": "ok"})

            return {
                "mode": "sql",
                "model": self.model,
                "db_type": self._active_db_mode(),
                "answer": answer,
                "needs_clarification": False,
                "sql": sql,
                "sql_error": sql_error,
                "sql_repaired": sql_repaired,
                "rows": rows,
                "chart": chart,
                "attribution": self._build_attribution(
                    status="error" if sql_error else ("repaired" if sql_repaired else "verified"),
                    verified=sql_error is None,
                    tables_used=self._tables_in_sql(sql, valid_tables),
                    row_count=len(rows) if sql_error is None else None,
                    sql_executed=sql,
                    sql_repaired=sql_repaired,
                    assumptions=["Auto-repaired SQL from database feedback"] if sql_repaired else [],
                    steps=steps,
                ),
                "latency_s": round(time.time() - t_start, 2),
            }

        if mode == "agent":
            tools = [
                {
                    "type": "function",
                    "function": {
                        "name": "distinct_values_check",
                        "description": "List distinct values of a column in a database table before filtering on categories or status.",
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
                {
                    "type": "function",
                    "function": {
                        "name": "ask_clarification",
                        "description": "Ask the user a concise clarifying question ONLY when the request is genuinely ambiguous (e.g., multiple matching tables/columns/statuses or missing metric) and provide 2-4 concrete clickable options.",
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "question": {"type": "string", "description": "Short clarifying question in the user's language"},
                                "reason": {"type": "string", "description": "Brief reason why clarification is needed"},
                                "options": {
                                    "type": "array",
                                    "items": {
                                        "type": "object",
                                        "properties": {
                                            "label": {"type": "string"},
                                            "prompt": {"type": "string"},
                                        },
                                        "required": ["label", "prompt"],
                                    },
                                },
                            },
                            "required": ["question", "options"],
                        },
                    },
                },
            ]

            amb = self._detect_chat_ambiguity(prompt, valid_tables, history, lang)
            if amb:
                return {
                    "mode": "agent",
                    "model": self.model,
                    "db_type": self._active_db_mode(),
                    "answer": amb["question"],
                    "needs_clarification": True,
                    "clarification": amb,
                    "sql": None,
                    "rows": [],
                    "chart": None,
                    "tool_trace": [],
                    "attribution": self._build_attribution(
                        status="clarification_needed",
                        verified=False,
                        tables_used=valid_tables[:5],
                        steps=[{"phase": "ambiguity", "label": amb["reason"], "status": "warn"}],
                    ),
                    "latency_s": round(time.time() - t_start, 2),
                }

            messages = [
                {
                    "role": "system",
                    "content": (
                        f"You are a reliable database analyst agent using {dialect}. "
                        "Rules:\n"
                        "1. Use distinct_values_check or range_values_check before filtering on uncertain category/status spellings.\n"
                        "2. If the user's question is genuinely ambiguous (unclear which table, metric, status value, or grouping they want), call ask_clarification with 2-4 concrete options grounded in real schema/values. Do NOT ask if the intent is clear.\n"
                        "3. Always verify facts via execute_sql. If execute_sql returns an error, inspect the error and call execute_sql again with corrected SQL.\n"
                        "4. Ground every number strictly in returned tool rows, and reply concisely in the user's language.\n\n"
                        f"Schema:\n{schema_ddl}"
                    ),
                }
            ]
            for h in history[-6:]:
                if isinstance(h, dict) and h.get("role") in ("user", "assistant") and h.get("content"):
                    messages.append({"role": h["role"], "content": str(h["content"])[:1500]})
            messages.append({"role": "user", "content": prompt})

            tool_trace = []
            steps = []
            last_sql, last_rows = None, []
            sql_errors_seen, sql_repaired = 0, False
            chart_override_type, chart_override_title = None, None
            valid_map = {t.lower(): t for t in valid_tables}

            for step in range(1, 7):
                msg, dt = self._call_llm(messages, tools=tools, temperature=0.0, max_tokens=420)
                tcalls = msg.get("tool_calls") or []
                if not tcalls:
                    verified = last_sql is not None
                    return {
                        "mode": "agent",
                        "model": self.model,
                        "db_type": self._active_db_mode(),
                        "answer": (msg.get("content") or "").strip(),
                        "needs_clarification": False,
                        "sql": last_sql,
                        "sql_repaired": sql_repaired,
                        "rows": last_rows,
                        "chart": _infer_chart(last_rows, prompt, chart_override_type, chart_override_title) if last_rows else None,
                        "tool_trace": tool_trace,
                        "attribution": self._build_attribution(
                            status="repaired" if sql_repaired else ("verified" if verified else "chat"),
                            verified=verified,
                            tables_used=self._tables_in_sql(last_sql or "", valid_tables),
                            row_count=len(last_rows) if verified else None,
                            sql_executed=last_sql or "",
                            sql_repaired=sql_repaired,
                            assumptions=["Agent self-corrected SQL after initial DB error"] if sql_repaired else [],
                            steps=steps + [{"phase": "llm", "label": "Final verified response", "latency_s": round(dt, 2), "status": "ok"}],
                        ),
                        "latency_s": round(time.time() - t_start, 2),
                    }

                messages.append(msg)
                for tc in tcalls:
                    fn = tc["function"]["name"]
                    raw_args = tc["function"].get("arguments", "{}")
                    try:
                        args = json.loads(raw_args) if isinstance(raw_args, str) else (raw_args or {})
                    except Exception:
                        args = {}

                    if fn == "ask_clarification":
                        q_txt = str(args.get("question") or "").strip()
                        raw_opts = args.get("options") if isinstance(args.get("options"), list) else []
                        opts = [
                            {"label": str(o.get("label", "")).strip(), "prompt": str(o.get("prompt") or o.get("label", "")).strip()}
                            for o in raw_opts[:4]
                            if isinstance(o, dict) and o.get("label")
                        ]
                        clar_obj = {
                            "original_prompt": prompt,
                            "question": q_txt or ("لطفاً درخواست خود را دقیق‌تر مشخص کنید." if lang == "fa" else "Could you clarify your request?"),
                            "reason": str(args.get("reason") or "").strip(),
                            "options": opts,
                        }
                        tool_trace.append({"step": step, "tool": fn, "args": args, "result": clar_obj, "latency_s": round(dt, 2)})
                        steps.append({"phase": "ambiguity", "label": clar_obj["reason"] or "Agent requested clarification", "latency_s": round(dt, 2), "status": "warn"})
                        return {
                            "mode": "agent",
                            "model": self.model,
                            "db_type": self._active_db_mode(),
                            "answer": clar_obj["question"],
                            "needs_clarification": True,
                            "clarification": clar_obj,
                            "sql": last_sql,
                            "rows": last_rows,
                            "chart": None,
                            "tool_trace": tool_trace,
                            "attribution": self._build_attribution(
                                status="clarification_needed",
                                verified=False,
                                tables_used=self._tables_in_sql(last_sql or "", valid_tables),
                                steps=steps,
                            ),
                            "latency_s": round(time.time() - t_start, 2),
                        }

                    try:
                        if fn in ("distinct_values_check", "range_values_check"):
                            raw_tbl = str(args["table_name"]).strip().strip('"')
                            tbl = valid_map.get(raw_tbl.lower())
                            col = re.sub(r"[^A-Za-z0-9_$#]", "", str(args["column_name"]))
                            if not tbl:
                                result_obj = {"error": f"Unknown table {raw_tbl}"}
                                steps.append({"phase": "tool", "label": f"{fn}({raw_tbl}.{col}) failed: unknown table", "status": "warn"})
                            else:
                                table_ref = self._quote_table(tbl)
                                if fn == "distinct_values_check":
                                    lim = "FETCH FIRST 50 ROWS ONLY" if is_oracle else "LIMIT 50"
                                    rows = self._run_select(f'SELECT DISTINCT "{col}" AS VAL FROM {table_ref} ORDER BY 1 {lim}')
                                    vals = [r["VAL"] for r in rows]
                                    result_obj = {"table": tbl, "column": col, "distinct_values": vals}
                                    steps.append({"phase": "tool", "label": f"Checked distinct values of {tbl}.{col} ({len(vals)} values)", "latency_s": round(dt, 2), "status": "ok"})
                                else:
                                    rows = self._run_select(f'SELECT MIN("{col}") AS MIN_VAL, MAX("{col}") AS MAX_VAL FROM {table_ref}')
                                    r0 = rows[0] if rows else {}
                                    result_obj = {"table": tbl, "column": col, "min": r0.get("MIN_VAL"), "max": r0.get("MAX_VAL")}
                                    steps.append({"phase": "tool", "label": f"Checked range of {tbl}.{col} ({r0.get('MIN_VAL')}..{r0.get('MAX_VAL')})", "latency_s": round(dt, 2), "status": "ok"})
                        elif fn == "execute_sql":
                            q_str = str(args.get("query") or "")
                            rows = self._run_select(q_str, max_rows=100)
                            last_sql = _strip_sql_fences(q_str)
                            last_rows = rows
                            if sql_errors_seen > 0:
                                sql_repaired = True
                            result_obj = {"rows": rows, "row_count": len(rows)}
                            steps.append({"phase": "repair" if sql_repaired else "sql", "label": f"Executed SQL ({len(rows)} rows)", "latency_s": round(dt, 2), "status": "ok"})
                        elif fn == "generate_chart":
                            chart_override_type = _normalize_chart_type(str(args.get("chart_type", "bar")))
                            chart_override_title = args.get("title") or chart_override_title
                            result_obj = {"status": "chart_configured", "chart_type": chart_override_type}
                            steps.append({"phase": "chart", "label": f"Configured {chart_override_type} chart", "status": "ok"})
                        else:
                            result_obj = {"error": f"Unknown tool {fn}"}
                            steps.append({"phase": "tool", "label": f"Unknown tool {fn}", "status": "warn"})
                    except Exception as e:
                        if fn == "execute_sql":
                            sql_errors_seen += 1
                        result_obj = {"error": str(e)}
                        steps.append({"phase": "tool", "label": f"{fn} error: {str(e)[:100]}", "status": "warn"})

                    tool_trace.append({"step": step, "tool": fn, "args": args, "result": result_obj, "latency_s": round(dt, 2)})
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.get("id", f"call_{step}"),
                            "name": fn,
                            "content": json.dumps(result_obj, ensure_ascii=False),
                        }
                    )

            return {
                "mode": "agent",
                "model": self.model,
                "db_type": self._active_db_mode(),
                "answer": "Agent reached maximum tool steps.",
                "needs_clarification": False,
                "sql": last_sql,
                "sql_repaired": sql_repaired,
                "rows": last_rows,
                "chart": _infer_chart(last_rows, prompt, chart_override_type, chart_override_title) if last_rows else None,
                "tool_trace": tool_trace,
                "attribution": self._build_attribution(
                    status="verified" if last_sql else "error",
                    verified=bool(last_sql),
                    tables_used=self._tables_in_sql(last_sql or "", valid_tables),
                    row_count=len(last_rows) if last_sql else None,
                    sql_executed=last_sql or "",
                    sql_repaired=sql_repaired,
                    steps=steps,
                ),
                "latency_s": round(time.time() - t_start, 2),
            }

        raise ValueError(f"Unsupported mode: {mode}")
