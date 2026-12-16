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


def _extract_json_object(text: str) -> dict:
    s = _strip_think(text or "").strip()
    s = re.sub(r"^```(?:json)?\s*", "", s, flags=re.I)
    s = re.sub(r"\s*```$", "", s).strip()
    try:
        obj = json.loads(s)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass
    start = s.find("{")
    end = s.rfind("}")
    if start != -1 and end > start:
        obj = json.loads(s[start : end + 1])
        if isinstance(obj, dict):
            return obj
    raise ValueError("LLM did not return a valid JSON object.")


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
    s = (raw or "").strip().lower().replace("_", "").replace("-", "").replace(" ", "")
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

        # Resolve label column
        lbl_req = str(chart_config.get("label_column") or "").strip()
        lbl_meta = col_lookup.get(lbl_req.lower()) if lbl_req else None
        if not lbl_meta:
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

    def handle_report_ai_search(self, payload: dict) -> dict:
        """
        Natural-language "Search with AI" for the Interactive Report.
        Translates Persian or English commands into structured Interactive Report actions:
          - Filter chips (add / replace / clear / keep)
          - View mode (`report` vs `chart`)
          - Chart config (all 9 types, label_column, value_column, aggregation, extra_column, title)
          - Sorting & visible columns
          - Optional cross-table `custom_sql` fallback if the user asks across multiple tables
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

        samples = self._sample_column_values(table_meta, is_oracle)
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
  "action": "report_update" | "custom_sql",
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
  "answer": "<1 short sentence confirming what changed, in {'Persian' if lang == 'fa' else 'English'}>"
}}

Important rules:
1. Prefer "action": "report_update" whenever the question can be answered on the active table "{tname}".
2. If the user asks to filter rows and view as a list/table (e.g. "آنهایی که نام فارسی دارند را بصورت لیست نمایش بده" / "show rows with non-empty X as a list"), set "view": "report", "filters_action": "replace", and add the filter chip (e.g. op="is_not_null", label="نام فارسی تهی نباشد").
3. If the user asks to show a chart (pie/bar/line/doughnut/radar/polarArea/scatter/bubble) while filters are already active (e.g. "بصورت نمودار دایره ای نمایش بده و شماره صفحه را هم نمایش بده"), set "filters_action": "keep", "view": "chart", and populate "chart_config". When the user asks to ALSO show another column (e.g. page number / شماره صفحه) on a chart, set "extra_column" to that column name (e.g. "PAGE_NUMBER")!
4. If the user asks a short follow-up like "نمودار میله ای هم" / "as bar chart too" / "switch to doughnut", keep all existing filters ("filters_action": "keep") and preserve the previous chart's label_column/value_column/aggregation/extra_column while changing only "type".
5. If the user asks to reset/clear filters or show all rows, set "filters_action": "clear" and "view": "report".
6. Use EXACT column names and EXACT sample value spellings (e.g., "فعال", "غیرفعال", "Active", "Completed").
"""

        user_content = f"User command: {prompt}"
        if len(valid_tables) > 1:
            user_content += f"\n\nFull DB schema (only needed if cross-table custom_sql is required):\n{schema_ddl[:3500]}"

        msg, llm_dt = self._call_llm(
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
            temperature=0.0,
            max_tokens=512,
        )

        plan = _extract_json_object(msg.get("content") or "")
        col_lookup = {c["name"].lower(): c for c in table_meta["column_meta"]}

        action = str(plan.get("action") or "report_update").lower()
        view = "chart" if str(plan.get("view") or cur_view).lower() == "chart" else "report"

        # Merge filters cleanly
        f_action = str(plan.get("filters_action") or "keep").lower()
        new_filters_raw = plan.get("filters") if isinstance(plan.get("filters"), list) else []
        cleaned_new = []
        for idx, f in enumerate(new_filters_raw):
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
            cleaned_new.append(
                {
                    "id": f"ai_{int(time.time() * 1000)}_{idx}",
                    "column": cm["name"],
                    "op": op,
                    "value": val,
                    "enabled": True,
                    "label": lbl,
                }
            )

        if f_action == "clear":
            final_filters = []
        elif f_action == "replace":
            final_filters = cleaned_new
        elif f_action == "add":
            # Avoid exact duplicates
            existing_keys = {(f.get("column"), f.get("op"), str(f.get("value"))) for f in cur_filters}
            final_filters = list(cur_filters)
            for nf in cleaned_new:
                k = (nf["column"], nf["op"], str(nf["value"]))
                if k not in existing_keys:
                    final_filters.append(nf)
        else:
            final_filters = list(cur_filters)

        # Merge chart config cleanly (preserving previous chart axes on follow-ups like "نمودار میله ای هم")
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
                "chart_config": merged_chart if merged_chart.get("enabled") else None,
                "custom_sql": custom_sql,
            }
        )

        report_result["view"] = view if (view == "chart" and report_result.get("chart")) else "report"
        report_result["chart_config"] = merged_chart if merged_chart.get("enabled") else (cur_chart_cfg if cur_chart_cfg.get("enabled") else None)
        report_result["ai_answer"] = str(plan.get("answer") or "").strip()
        report_result["ai_action"] = action
        report_result["ai_latency_s"] = round(time.time() - t_start, 2)
        report_result["llm_latency_s"] = round(llm_dt, 2)
        return report_result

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
            elif self.backend in ("vllm", "llamacpp"):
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
        dialect, schema_ddl, valid_tables = self._active_dialect_and_schema()
        is_oracle = self.oracle_conn is not None

        if mode == "chat":
            msgs = [{"role": "system", "content": "You are a concise, helpful SQL and Oracle Database assistant running on local Qwen3.5-9B. Reply in the same language as the user (Persian or English)."}]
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
                    f"Question: {prompt}\nSQL: {sql}\nRows (JSON): {json.dumps(rows[:30], ensure_ascii=False)}\n"
                    "Write a concise 1-2 sentence answer strictly grounded in these rows, in the same language as the Question."
                )
                nmsg, _ = self._call_llm([{"role": "user", "content": nar_prompt}], max_tokens=200)
                answer = (nmsg.get("content") or "").strip()
                chart = _infer_chart(rows, prompt)

            return {
                "mode": "sql",
                "model": self.model,
                "db_type": self._active_db_mode(),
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
                        "run SELECT queries, and optionally configure charts, then answer concisely in the user's language.\n"
                        f"Schema:\n{schema_ddl}"
                    ),
                },
                {"role": "user", "content": prompt},
            ]

            tool_trace = []
            last_sql, last_rows = None, []
            chart_override_type, chart_override_title = None, None
            valid_map = {t.lower(): t for t in valid_tables}

            for step in range(1, 6):
                msg, dt = self._call_llm(messages, tools=tools, temperature=0.0, max_tokens=384)
                tcalls = msg.get("tool_calls") or []
                if not tcalls:
                    return {
                        "mode": "agent",
                        "model": self.model,
                        "db_type": self._active_db_mode(),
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
                            raw_tbl = str(args["table_name"]).strip().strip('"')
                            tbl = valid_map.get(raw_tbl.lower())
                            col = re.sub(r"[^A-Za-z0-9_$#]", "", str(args["column_name"]))
                            if not tbl:
                                result_obj = {"error": f"Unknown table {raw_tbl}"}
                            else:
                                table_ref = self._quote_table(tbl)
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
                            "content": json.dumps(result_obj, ensure_ascii=False),
                        }
                    )

            return {
                "mode": "agent",
                "model": self.model,
                "db_type": self._active_db_mode(),
                "answer": "Agent reached maximum tool steps.",
                "sql": last_sql,
                "rows": last_rows,
                "chart": _infer_chart(last_rows, prompt, chart_override_type, chart_override_title) if last_rows else None,
                "tool_trace": tool_trace,
                "latency_s": round(time.time() - t_start, 2),
            }

        raise ValueError(f"Unsupported mode: {mode}")
