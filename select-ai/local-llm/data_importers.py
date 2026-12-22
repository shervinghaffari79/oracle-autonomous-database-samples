#!/usr/bin/env python3
"""
Multi-format tabular data importer for the Local LLM Interactive Report Engine.
Converts uploaded files or pasted text into a queryable SQLite database using
Python stdlib only (optional `pyarrow` for Parquet).

Supported formats:
  - CSV (.csv) — auto-detects delimiter (comma, semicolon, tab, pipe) & encoding (incl. UTF-8, cp1256 Persian)
  - TSV (.tsv)
  - JSON (.json) — array of objects, {table: [...]} multi-table map, wrapper object, or single object
  - JSONL / NDJSON (.jsonl, .ndjson)
  - Excel (.xlsx) — multi-sheet stdlib XML/ZIP parser (shared strings, inline strings, date serials)
  - XML (.xml) — flattens repeated record elements & attributes into table(s)
  - SQLite (.db, .sqlite, .sqlite3) — saved to a managed temp file and opened read-only
  - SQL dump (.sql) — creates & populates tables in an isolated SQLite DB safely
  - Parquet (.parquet) — supported when `pyarrow` is installed
"""

import csv
import datetime
import io
import json
import os
import re
import sqlite3
import tempfile
import xml.etree.ElementTree as ET
import zipfile

SUPPORTED_UPLOAD_EXTENSIONS = (
    ".csv",
    ".tsv",
    ".json",
    ".jsonl",
    ".ndjson",
    ".xlsx",
    ".xml",
    ".sql",
    ".sqlite",
    ".sqlite3",
    ".db",
    ".parquet",
)

MAX_IMPORT_BYTES = 50 * 1024 * 1024  # 50 MB decoded upload cap

_INT_RE = re.compile(r"^[+-]?\d+$")
_FLOAT_RE = re.compile(r"^[+-]?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?$")
_CELL_REF_RE = re.compile(r"^([A-Za-z]+)(\d+)$")
_EXCEL_BUILTIN_DATE_FMTS = {14, 15, 16, 17, 18, 19, 20, 21, 22, 27, 28, 29, 30, 31, 36, 45, 46, 47, 50, 57}


def _strip_ns(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def sanitize_identifier(raw: str, fallback: str = "COL") -> str:
    s = str(raw or "").strip().strip("\ufeff")
    s = s.replace('"', "").replace("\n", " ").replace("\r", " ").replace("\t", " ")
    s = re.sub(r"\s+", "_", s)
    s = re.sub(r"[^\w]", "_", s)
    s = re.sub(r"_+", "_", s).strip("_")
    if not s:
        s = fallback
    if s[0].isdigit():
        s = f"T_{s}" if fallback.startswith("TABLE") else f"C_{s}"
    return s[:64]


def _dedupe_names(names: list[str], fallback_prefix: str = "COL") -> list[str]:
    out = []
    seen: dict[str, int] = {}
    for idx, n in enumerate(names):
        base = sanitize_identifier(n, f"{fallback_prefix}_{idx + 1}")
        key = base.lower()
        if key not in seen:
            seen[key] = 1
            out.append(base)
        else:
            seen[key] += 1
            cand = f"{base}_{seen[key]}"
            while cand.lower() in seen:
                seen[key] += 1
                cand = f"{base}_{seen[key]}"
            seen[cand.lower()] = 1
            out.append(cand)
    return out


def decode_text_bytes(raw: bytes) -> str:
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    for enc in ("utf-8-sig", "cp1256", "latin-1"):
        try:
            return raw.decode(enc)
        except Exception:
            continue
    return raw.decode("utf-8", errors="replace")


def _coerce_value(val, sql_type: str):
    if val is None:
        return None
    if isinstance(val, bool):
        return 1 if val else 0
    if isinstance(val, (dict, list)):
        return json.dumps(val, ensure_ascii=False)
    s = str(val).strip()
    if s == "" or s.lower() in ("null", "none", "nan"):
        return None
    if sql_type == "INTEGER":
        if isinstance(val, int):
            return val
        clean = s.replace(",", "")
        try:
            return int(clean)
        except Exception:
            return None
    if sql_type == "REAL":
        if isinstance(val, (int, float)):
            return float(val)
        clean = s.replace(",", "")
        try:
            return float(clean)
        except Exception:
            return None
    return val if isinstance(val, str) else str(val)


def infer_sqlite_type(values: list) -> str:
    non_empty = []
    for v in values:
        if v is None:
            continue
        if isinstance(v, bool):
            non_empty.append("1" if v else "0")
            continue
        if isinstance(v, (dict, list)):
            return "TEXT"
        s = str(v).strip()
        if s == "" or s.lower() in ("null", "none", "nan"):
            continue
        non_empty.append(s)
    if not non_empty:
        return "TEXT"

    all_int = True
    all_real = True
    for s in non_empty:
        clean = s.replace(",", "")
        # Keep leading-zero strings (e.g. zip codes "00123", phone "0912...") as TEXT
        digits = clean.lstrip("+-")
        if len(digits) > 1 and digits.startswith("0") and "." not in digits:
            return "TEXT"
        if len(digits) > 15 and _INT_RE.match(clean):
            return "TEXT"
        if not _INT_RE.match(clean):
            all_int = False
        if not _FLOAT_RE.match(clean):
            all_real = False
            break
    if all_int:
        return "INTEGER"
    if all_real:
        return "REAL"
    return "TEXT"


def _unique_table_name(conn: sqlite3.Connection, desired: str) -> str:
    existing = {
        r[0].lower()
        for r in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'view')").fetchall()
    }
    base = sanitize_identifier(desired, "IMPORTED_TABLE").upper()
    if base.lower() not in existing:
        return base
    i = 2
    while f"{base}_{i}".lower() in existing:
        i += 1
    return f"{base}_{i}"


def load_table_into_sqlite(conn: sqlite3.Connection, table_name: str, headers: list[str], rows: list[list]) -> str:
    if not headers and rows:
        headers = [f"COL_{i + 1}" for i in range(max(len(r) for r in rows))]
    if not headers:
        raise ValueError(f"No columns found for table '{table_name}'.")

    cols = _dedupe_names(headers, "COL")
    n_cols = len(cols)
    norm_rows = []
    for r in rows:
        if r is None:
            continue
        lst = list(r)
        if not any(v is not None and str(v).strip() != "" for v in lst):
            continue
        if len(lst) < n_cols:
            lst.extend([None] * (n_cols - len(lst)))
        elif len(lst) > n_cols:
            lst = lst[:n_cols]
        norm_rows.append(lst)

    col_types = [infer_sqlite_type([r[i] for r in norm_rows]) for i in range(n_cols)]
    final_name = _unique_table_name(conn, table_name)
    defs = ", ".join(f'"{cols[i]}" {col_types[i]}' for i in range(n_cols))
    conn.execute(f'CREATE TABLE "{final_name}" ({defs})')

    if norm_rows:
        placeholders = ", ".join("?" for _ in range(n_cols))
        quoted_cols = ", ".join(f'"{c}"' for c in cols)
        typed_rows = (
            tuple(_coerce_value(r[i], col_types[i]) for i in range(n_cols))
            for r in norm_rows
        )
        conn.executemany(
            f'INSERT INTO "{final_name}" ({quoted_cols}) VALUES ({placeholders})',
            typed_rows,
        )
    return final_name


def _dicts_to_table(records: list) -> tuple[list[str], list[list]]:
    # Keep tuple paths until header deduplication so "a_b" and {"a":{"b":...}}
    # cannot silently overwrite each other. Lists remain JSON-valued cells.
    def fields(obj, path=()):
        if isinstance(obj, dict) and obj:
            for key, value in obj.items():
                yield from fields(value, path + (str(key),))
        else:
            yield path or ("value",), obj

    normalized = [dict(fields(rec)) for rec in records]
    paths = list(dict.fromkeys(key for row in normalized for key in row))
    return ["_".join(path) for path in paths], [[row.get(key) for key in paths] for row in normalized]


def parse_csv_tsv(text: str, delimiter: str | None = None) -> tuple[list[str], list[list]]:
    content = (text or "").lstrip("\ufeff")
    if not content.strip():
        raise ValueError("Input CSV/TSV content is empty.")

    if not delimiter:
        sample = content[:8192]
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
            delimiter = dialect.delimiter
        except Exception:
            first_line = sample.splitlines()[0] if sample.splitlines() else ""
            counts = {d: first_line.count(d) for d in (",", ";", "\t", "|")}
            delimiter = max(counts, key=counts.get) if max(counts.values()) > 0 else ","

    reader = csv.reader(io.StringIO(content), delimiter=delimiter)
    all_rows = [r for r in reader if any(str(cell).strip() != "" for cell in r)]
    if not all_rows:
        raise ValueError("No data rows found in CSV/TSV input.")
    headers = [str(h).strip() or f"COL_{i + 1}" for i, h in enumerate(all_rows[0])]
    for index, row in enumerate(all_rows[1:], 2):
        if len(row) > len(headers):
            raise ValueError(f"Record {index} has {len(row)} fields but the header has {len(headers)}. Check the delimiter and quote fields containing it.")
    data_rows = all_rows[1:]
    return headers, data_rows


def parse_json_text(text: str, default_name: str) -> list[tuple[str, list[str], list[list]]]:
    obj = json.loads((text or "").lstrip("\ufeff"))
    if isinstance(obj, list):
        if not obj:
            raise ValueError("JSON array is empty.")
        headers, rows = _dicts_to_table(obj)
        return [(default_name, headers, rows)]
    if isinstance(obj, dict):
        # Multi-table dict: {"orders": [{...}], "customers": [{...}]}
        list_keys = [k for k, v in obj.items() if isinstance(v, list) and v and all(isinstance(x, dict) for x in v[:5])]
        if list_keys:
            # Check if it's a single wrapper dict like {"data": [...], "meta": {...}}
            if len(list_keys) == 1 and list_keys[0].lower() in ("data", "rows", "items", "records", "results", "result", "table", "values"):
                headers, rows = _dicts_to_table(obj[list_keys[0]])
                return [(default_name, headers, rows)]
            tables = []
            for k in list_keys:
                headers, rows = _dicts_to_table(obj[k])
                tables.append((str(k), headers, rows))
            return tables
        # Single record dict
        headers, rows = _dicts_to_table([obj])
        return [(default_name, headers, rows)]
    raise ValueError("Unsupported JSON structure: expected an array of objects or an object containing row arrays.")


def parse_jsonl_text(text: str, default_name: str) -> list[tuple[str, list[str], list[list]]]:
    records = []
    for ln_no, line in enumerate((text or "").lstrip("\ufeff").splitlines(), 1):
        s = line.strip()
        if not s:
            continue
        try:
            records.append(json.loads(s))
        except Exception as e:
            raise ValueError(f"Invalid JSON on line {ln_no}: {e}")
    if not records:
        raise ValueError("No records found in JSONL/NDJSON input.")
    headers, rows = _dicts_to_table(records)
    return [(default_name, headers, rows)]


def _col_letters_to_index(letters: str) -> int:
    idx = 0
    for ch in letters.upper():
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx - 1


def _excel_serial_to_iso(serial_val: float) -> str:
    try:
        base = datetime.datetime(1899, 12, 30)
        dt = base + datetime.timedelta(days=float(serial_val))
        if abs(serial_val - round(serial_val)) < 1e-6:
            return dt.strftime("%Y-%m-%d")
        return dt.strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return str(serial_val)


def parse_xlsx_bytes(raw: bytes) -> list[tuple[str, list[str], list[list]]]:
    """Pure stdlib .xlsx reader returning (sheet_name, headers, rows) for each non-empty sheet."""
    tables = []
    with zipfile.ZipFile(io.BytesIO(raw), "r") as zf:
        if sum(entry.file_size for entry in zf.infolist()) > 4 * MAX_IMPORT_BYTES:
            raise ValueError("Workbook expands beyond 200 MB. Split it into smaller files.")
        names = set(zf.namelist())

        # Shared strings table
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in names:
            ss_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in ss_root:
                if _strip_ns(si.tag) != "si":
                    continue
                parts = []
                for node in si.iter():
                    if _strip_ns(node.tag) == "t" and node.text:
                        parts.append(node.text)
                shared_strings.append("".join(parts))

        # Date-formatted cell style indices (from xl/styles.xml)
        date_style_idxs: set[int] = set()
        if "xl/styles.xml" in names:
            try:
                st_root = ET.fromstring(zf.read("xl/styles.xml"))
                custom_date_fmts: set[int] = set()
                for el in st_root.iter():
                    if _strip_ns(el.tag) == "numFmt":
                        fmt_id = int(el.attrib.get("numFmtId", "-1"))
                        code = (el.attrib.get("formatCode") or "").lower()
                        code_clean = re.sub(r'"[^"]*"|\[[^\]]*\]|\\.', "", code)
                        if any(ch in code_clean for ch in ("y", "d")) and not code_clean.strip() in ("general", "@"):
                            custom_date_fmts.add(fmt_id)
                for el in st_root:
                    if _strip_ns(el.tag) == "cellXfs":
                        for idx, xf in enumerate(el):
                            nf = int(xf.attrib.get("numFmtId", "0"))
                            if nf in _EXCEL_BUILTIN_DATE_FMTS or nf in custom_date_fmts:
                                date_style_idxs.add(idx)
            except Exception:
                pass

        # Sheet list & rel targets
        rels_map: dict[str, str] = {}
        if "xl/_rels/workbook.xml.rels" in names:
            rels_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
            for rel in rels_root:
                rid = rel.attrib.get("Id")
                target = rel.attrib.get("Target", "")
                if rid and target:
                    if target.startswith("/"):
                        norm = target.lstrip("/")
                    elif target.startswith("xl/"):
                        norm = target
                    else:
                        norm = "xl/" + target.lstrip("./")
                    rels_map[rid] = norm

        sheets: list[tuple[str, str]] = []
        if "xl/workbook.xml" in names:
            wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
            for el in wb_root.iter():
                if _strip_ns(el.tag) == "sheet":
                    sname = el.attrib.get("name") or f"Sheet{len(sheets) + 1}"
                    rid = ""
                    for ak, av in el.attrib.items():
                        if _strip_ns(ak) == "id":
                            rid = av
                            break
                    target = rels_map.get(rid) or f"xl/worksheets/sheet{len(sheets) + 1}.xml"
                    if target in names:
                        sheets.append((sname, target))
        if not sheets:
            for nm in sorted(names):
                if re.match(r"^xl/worksheets/sheet\d+\.xml$", nm):
                    sheets.append((os.path.splitext(os.path.basename(nm))[0], nm))

        for sname, spath in sheets:
            sroot = ET.fromstring(zf.read(spath))
            parsed_rows: list[list] = []
            max_col = 0
            for el in sroot.iter():
                if _strip_ns(el.tag) != "row":
                    continue
                row_dict: dict[int, object] = {}
                next_col = 0
                for c_el in el:
                    if _strip_ns(c_el.tag) != "c":
                        continue
                    ref = c_el.attrib.get("r", "")
                    m = _CELL_REF_RE.match(ref)
                    cidx = _col_letters_to_index(m.group(1)) if m else next_col
                    next_col = cidx + 1
                    ctype = c_el.attrib.get("t", "")
                    style_idx = int(c_el.attrib.get("s", "-1")) if c_el.attrib.get("s", "").isdigit() else -1
                    val = None
                    if ctype == "inlineStr":
                        parts = [t_el.text for t_el in c_el.iter() if _strip_ns(t_el.tag) == "t" and t_el.text]
                        val = "".join(parts)
                    else:
                        v_el = next((ch for ch in c_el if _strip_ns(ch.tag) == "v"), None)
                        raw_v = v_el.text if v_el is not None else None
                        if raw_v is not None:
                            if ctype == "s":
                                try:
                                    val = shared_strings[int(raw_v)]
                                except Exception:
                                    val = raw_v
                            elif ctype == "b":
                                val = "true" if raw_v in ("1", "true", "TRUE") else "false"
                            elif ctype in ("str", "e"):
                                val = raw_v
                            else:
                                # Numeric or Excel date serial
                                try:
                                    num_v = float(raw_v)
                                    if style_idx in date_style_idxs and 1 <= num_v <= 2958465:
                                        val = _excel_serial_to_iso(num_v)
                                    else:
                                        val = int(num_v) if num_v.is_integer() and abs(num_v) < 1e15 else num_v
                                except Exception:
                                    val = raw_v
                    row_dict[cidx] = val
                    if cidx + 1 > max_col:
                        max_col = cidx + 1
                if row_dict and any(v is not None and str(v).strip() != "" for v in row_dict.values()):
                    parsed_rows.append([row_dict.get(i) for i in range(max_col)])

            if len(parsed_rows) >= 1 and max_col >= 1:
                # Pad all rows to max_col
                headers = [
                    str(parsed_rows[0][i]).strip() if (i < len(parsed_rows[0]) and parsed_rows[0][i] is not None and str(parsed_rows[0][i]).strip() != "")
                    else f"COL_{i + 1}"
                    for i in range(max_col)
                ]
                data_rows = parsed_rows[1:]
                tables.append((sname, headers, data_rows))

    if not tables:
        raise ValueError("No non-empty sheets found in Excel workbook.")
    return tables


def parse_xml_bytes(raw: bytes, default_name: str) -> list[tuple[str, list[str], list[list]]]:
    text = decode_text_bytes(raw).lstrip("\ufeff")
    root = ET.fromstring(text)

    # Prefer direct children if root has multiple repeated child tags
    direct = list(root)
    if direct:
        counts: dict[str, int] = {}
        for ch in direct:
            t = _strip_ns(ch.tag)
            counts[t] = counts.get(t, 0) + 1
        top_tag, top_cnt = max(counts.items(), key=lambda kv: kv[1])
        record_elems = [ch for ch in direct if _strip_ns(ch.tag) == top_tag] if (top_cnt >= 2 or len(direct) == 1) else direct
    else:
        record_elems = [root]

    # If the chosen record element is just a container wrapping repeating items (e.g. <dataset><rows><row>...</row></rows></dataset>)
    if len(record_elems) == 1 and list(record_elems[0]):
        nested = list(record_elems[0])
        if all(list(x) or x.attrib for x in nested):
            record_elems = nested

    records = []
    for elem in record_elems:
        rec: dict[str, object] = {}
        for ak, av in elem.attrib.items():
            rec[_strip_ns(ak)] = av
        children = list(elem)
        if children:
            for ch in children:
                ck = _strip_ns(ch.tag)
                if list(ch):
                    rec[ck] = "".join(ch.itertext()).strip()
                else:
                    rec[ck] = (ch.text or "").strip()
        elif elem.text and elem.text.strip():
            rec["value"] = elem.text.strip()
        if rec:
            records.append(rec)

    if not records:
        raise ValueError("No structured row elements found in XML file.")
    headers, rows = _dicts_to_table(records)
    return [(default_name, headers, rows)]


def parse_parquet_bytes(raw: bytes, default_name: str) -> list[tuple[str, list[str], list[list]]]:
    try:
        import pyarrow.parquet as pq
    except ImportError:
        raise RuntimeError("Parquet import requires 'pyarrow'. Install with: pip install pyarrow")
    table = pq.read_table(io.BytesIO(raw))
    headers = list(table.column_names)
    col_lists = [table.column(i).to_pylist() for i in range(len(headers))]
    n_rows = len(col_lists[0]) if col_lists else 0
    rows = [[col_lists[c][r] for c in range(len(headers))] for r in range(n_rows)]
    return [(default_name, headers, rows)]


def import_sql_script(conn: sqlite3.Connection, sql_text: str) -> None:
    cleaned = (sql_text or "").lstrip("\ufeff")
    # Block dangerous SQLite directives while permitting standard CREATE/INSERT/VIEW scripts
    forbidden = re.compile(
        r"\b(ATTACH|DETACH|LOAD_EXTENSION|PRAGMA\s+WRITABLE_SCHEMA)\b",
        flags=re.IGNORECASE,
    )
    if forbidden.search(cleaned):
        raise ValueError("SQL script contains disallowed directives (ATTACH/DETACH/LOAD_EXTENSION).")
    conn.executescript(cleaned)
    conn.commit()


def import_file_into_sqlite(
    *,
    filename: str,
    raw_bytes: bytes,
    existing_conn: sqlite3.Connection | None = None,
    mode: str = "replace",
    fmt_override: str = "",
) -> tuple[sqlite3.Connection, str | None, list[str]]:
    """
    Import a file (or raw text bytes) into a SQLite connection.
    Returns (sqlite_conn, temp_file_path_or_None, imported_table_names).
    For .db/.sqlite/.sqlite3 uploads, saves bytes to a temp file and opens read-only.
    For tabular formats, builds/appends into an in-memory SQLite DB.
    """
    if len(raw_bytes) > MAX_IMPORT_BYTES:
        raise ValueError(f"Uploaded file exceeds maximum allowed size ({MAX_IMPORT_BYTES // (1024 * 1024)} MB).")

    ext = (fmt_override or os.path.splitext(filename or "")[1]).lower().strip()
    if ext and not ext.startswith("."):
        ext = "." + ext
    base_name = sanitize_identifier(os.path.splitext(os.path.basename(filename or "IMPORTED_DATA"))[0], "TABLE")

    if ext in (".db", ".sqlite", ".sqlite3"):
        fd, tmp_path = tempfile.mkstemp(prefix="apex_upload_", suffix=ext)
        conn = None
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(raw_bytes)
            conn = sqlite3.connect(f"file:{tmp_path}?mode=ro", uri=True, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            tables = [
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type IN ('table', 'view') AND name NOT LIKE 'sqlite_%' ORDER BY name"
                ).fetchall()
            ]
            if not tables:
                conn.close()
                os.unlink(tmp_path)
                raise ValueError("Uploaded SQLite database contains no tables.")
            return conn, tmp_path, tables
        except Exception:
            if conn is not None:
                conn.close()
            if os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except Exception:
                    pass
            raise

    reuse = mode == "append" and existing_conn is not None
    if reuse:
        conn = existing_conn
        before_tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'view')").fetchall()
        }
    else:
        conn = sqlite3.connect(":memory:", check_same_thread=False)
        conn.row_factory = sqlite3.Row
        before_tables = set()

    try:
        return _import_tables(conn, raw_bytes, ext, base_name, before_tables)
    except Exception:
        if not reuse:
            conn.close()
        raise


def _import_tables(conn, raw_bytes, ext, base_name, before_tables):
    if ext == ".sql":
        import_sql_script(conn, decode_text_bytes(raw_bytes))
        after_tables = [
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table', 'view') AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
        ]
        added = [t for t in after_tables if t not in before_tables] or after_tables
        if not added:
            raise ValueError("SQL script executed but created no tables.")
        return conn, None, added

    if ext == ".csv":
        headers, rows = parse_csv_tsv(decode_text_bytes(raw_bytes), delimiter=None)
        parsed_tables = [(base_name, headers, rows)]
    elif ext == ".tsv":
        headers, rows = parse_csv_tsv(decode_text_bytes(raw_bytes), delimiter="\t")
        parsed_tables = [(base_name, headers, rows)]
    elif ext == ".json":
        parsed_tables = parse_json_text(decode_text_bytes(raw_bytes), base_name)
    elif ext in (".jsonl", ".ndjson"):
        parsed_tables = parse_jsonl_text(decode_text_bytes(raw_bytes), base_name)
    elif ext == ".xlsx":
        parsed_tables = parse_xlsx_bytes(raw_bytes)
    elif ext == ".xml":
        parsed_tables = parse_xml_bytes(raw_bytes, base_name)
    elif ext == ".parquet":
        parsed_tables = parse_parquet_bytes(raw_bytes, base_name)
    else:
        # Attempt graceful auto-detection (JSON vs CSV)
        txt = decode_text_bytes(raw_bytes).lstrip("\ufeff").strip()
        if txt.startswith(("{", "[")):
            parsed_tables = parse_json_text(txt, base_name)
        elif txt.startswith("<"):
            parsed_tables = parse_xml_bytes(raw_bytes, base_name)
        else:
            headers, rows = parse_csv_tsv(txt, delimiter=None)
            parsed_tables = [(base_name, headers, rows)]

    imported_names = []
    with conn:
        conn.execute("BEGIN")
        for t_raw, headers, rows in parsed_tables:
            imported_names.append(load_table_into_sqlite(conn, t_raw, headers, rows))
    return conn, None, imported_names
