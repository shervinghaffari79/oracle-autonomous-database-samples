"""Request-scoped business definitions. Never mutate cached catalog objects."""
import json
import re


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def report_state(state):
    """Bound the history by fields, keeping each embedded JSON object valid."""
    if not isinstance(state, dict):
        return {}
    result = {k: str(state[k])[:120] for k in ("view", "sort_by", "sort_dir") if state.get(k)}
    chart = state.get("chart_config")
    if isinstance(chart, dict):
        result["chart"] = {k: str(chart[k])[:100] for k in
                           ("type", "label_column", "secondary_label_column", "aggregation", "value_column", "label_mode")
                           if chart.get(k)}
    if state.get("row_search"):
        result["row_search"] = state["row_search"]
    if state.get("custom_sql"):
        result["custom_sql"] = str(state["custom_sql"])[:1200]
    result["filters"] = [[f.get("column"), f.get("op"), f.get("value")] for f in
                         (state.get("filters") or []) if isinstance(f, dict) and f.get("enabled", True)]
    return result


def recent_turns(history):
    turns = []
    for h in (history or [])[-4:]:
        if not isinstance(h, dict):
            continue
        turn = {k: str(h[k])[:limit] for k, limit in (("prompt", 300), ("answer", 180)) if h.get(k)}
        state = report_state(h.get("state"))
        if state:
            state.pop("custom_sql", None)
            if len(compact(state)) <= 600:
                turn["state"] = state
        turns.append(turn)
    return compact(turns)


def label_request(prompt):
    """Recognize standalone annotation changes, never swallow a data edit."""
    text = re.sub(r"[.,!?؟،\u200c\s-]+", " ", prompt.casefold()).strip()
    if len(text) > 180:
        return None
    allowed = set("""
        show display use switch to please the each of category categories or and chart charts data on in
        as for its their instead rather than only numeric numerical number numbers value values label
        labels name names title titles add put enable turn off hide remove both with all marks points
        bars slices this graph plot it change make visible annotations
        نمایش بده بدهید نشان نام عنوان برچسب به جای مقادیر مقدار عددی اعداد عدد را هر دسته بندی روی
        نمودار فقط ها های و هم با اضافه کن کنید حذف مخفی داده نمایشگر هر دو اسامی لطفا
    """.split())
    if not set(text.split()) <= allowed:
        return None
    # Ignore the displaced mode when the instruction says "X instead of Y".
    desired = re.split(r"\b(?:instead of|rather than|به جای)\b", text, maxsplit=1)[0]
    if text.startswith("به جای "):
        desired = re.sub(r"^به جای (?:مقدار عددی|مقدار|مقادیر|عدد|اعداد|نام|عنوان|برچسب ها|برچسب) ", "", text)
    names = re.search(r"\b(labels?|names?|titles?|annotations|نام|اسامی|عنوان|برچسب)\b", desired)
    numbers = re.search(r"\b(values?|numbers?|مقادیر|مقدار|اعداد|عدد)\b", desired)
    if names and re.search(r"\b(hide|remove|off|حذف|مخفی)\b", desired):
        return "none"
    if names and numbers and re.search(r"\b(and|with|both|و|با)\b", desired):
        return "both"
    if numbers and not re.search(r"\b(names?|titles?|نام|عنوان)\b", desired):
        return "value"
    if names:
        return "label"
    return None


def quote(identifier):
    return '"' + identifier.replace('"', '""') + '"'


class SchemaContext:
    """Rank real catalog objects before applying table and column budgets."""

    def __init__(self, backend, active, payload, prior_sql=""):
        self.db = backend
        self.tables = {t["name"]: t for t in backend._active_tables_meta()}
        self.active = active["name"]
        prompt = payload.get("prompt") or ""
        self.question = self.normalize(prompt)
        previous = (payload.get("clarification_context") or {}).get("original_prompt", "")
        self.context = self.normalize(" ".join([previous, str(payload.get("first_prompt") or "")[:400],
            prior_sql or "", payload.get("custom_sql") or "",
            compact(payload.get("filters")), compact(payload.get("chart_config")),
            compact(payload.get("report_state")), str(payload.get("sort_by") or "")]))
        self.defined = (payload.get("dictionary") or {}).get("columns") or {}
        self.categories = {k for k, d in self.defined.items() if d.get("values") or d.get("lookup")}
        self.lookups = {d["lookup"]["table"] for d in self.defined.values() if d.get("lookup")}
        self.keys = {n: set(t.get("primary_key", [])) for n, t in self.tables.items()}
        neighbors = {n: [] for n in self.tables}
        for name, table in self.tables.items():
            for fk in table.get("foreign_keys", []):
                other = fk["table"]
                if other in self.tables:
                    neighbors[name].append(other)
                    neighbors[other].append(name)
                    self.keys[name].update(fk["columns"])
                    self.keys[other].update(fk["references"])

        # Include bridge tables on paths to explicitly requested objects.
        parent = {self.active: None}
        queue = [self.active]
        for name in queue:
            for other in neighbors[name]:
                if other not in parent:
                    queue.append(other)
                    parent[other] = name

        def priority(name):
            if self.normalize(name) in self.question:
                return 0
            if self.normalize(name) in self.context or name in self.lookups:
                return 1
            if any(self.normalize(c) in self.question for c in self.tables[name]["columns"]):
                return 2
            return 3 if name in neighbors[self.active] else 4

        self.order = [self.active]
        included = set(self.order)
        for name in sorted(self.tables, key=priority):
            while name and name not in included:
                self.order.append(name)
                included.add(name)
                name = parent.get(name)

    @staticmethod
    def normalize(value):
        return " " + " ".join(re.findall(r"[^\W_]+", value.casefold())) + " "

    def columns(self, name):
        def rank(c):
            field = c["name"]
            labels = [self.normalize(v) for v in (field, c.get("label_fa"), c.get("comment")) if v]
            return (not any(v in self.question for v in labels),
                    not any(v in self.context for v in labels),
                    field not in self.keys[name],
                    not (name == self.active and field in self.defined))
        return sorted(self.tables[name]["column_meta"], key=rank)

    def describe(self, budget=5200):
        lines = ["Use declared keys and documented lookups for joins. Match every part of a composite key. "
                 "Identify what one row represents before aggregating. Group by dimensions, never sum identifiers. "
                 "Pre-aggregate detail rows before joining if a one-to-many join would duplicate measures. "
                 "If the join path or grain is ambiguous, ask for clarification. Schema subset:"]
        for name in self.order:
            t = self.tables[name]
            header = self.db._quote_table(name)
            if t.get("primary_key"):
                header += " PRIMARY KEY (" + ", ".join(map(quote, t["primary_key"])) + ")"
            for fk in t.get("foreign_keys", []):
                if fk["table"] in self.tables and len(fk["columns"]) == len(fk["references"]):
                    header += (" FOREIGN KEY (" + ", ".join(map(quote, fk["columns"])) + ") REFERENCES "
                               + self.db._quote_table(fk["table"]) + " (" + ", ".join(map(quote, fk["references"])) + ")")
            remaining = budget - len("\n".join(lines)) - len(header) - 12
            if remaining < 40:
                break
            fields = []
            room = min(remaining, 1450 if name == self.active else 880)
            for col in self.columns(name):
                part = quote(col["name"]) + " " + col["type"]
                if col.get("comment"):
                    part += " " + compact(col["comment"][:65])
                if len(part) + 2 > room:
                    fields.append("…")
                    break
                fields.append(part)
                room -= len(part) + 2
            lines.append(header + " [" + ", ".join(fields) + "]")
        return "\n".join(lines)


class Dictionary:
    def __init__(self, backend, payload, table):
        self.db = backend
        self.table = table
        self.related = payload.get("related") or []
        self.docs = payload.get("dictionary") or {}
        self.columns = self.docs.get("columns") or {}
        self.maps = {}
        self.prompt = str(payload.get("prompt") or "").casefold()

    def dimensions(self):
        keys = set(self.table.get("primary_key", []))
        for fk in self.table.get("foreign_keys", []):
            keys.update(fk["columns"])
        return keys | {name for name, doc in self.columns.items() if doc.get("values") or doc.get("lookup")}

    def lookup(self, spec, codes=None):
        target = self.db._resolve_table(spec["table"])
        key, title = spec["key"], spec["title"]
        if any(c not in target["columns"] for c in (key, title)):
            raise ValueError("Lookup columns changed. Update the data dictionary.")
        oracle = self.db.oracle_conn is not None
        expr = f"TO_CHAR({quote(key)})" if oracle else f"CAST({quote(key)} AS TEXT)"
        sql = f"SELECT {expr} AS CODE, MIN({quote(title)}) AS TITLE FROM {self.db._quote_table(target['name'])}"
        params = []
        limit = 100
        if codes:
            params = list(dict.fromkeys(codes))
            binds = ",".join(f":{i+1}" if oracle else "?" for i in range(len(params)))
            sql += f" WHERE {expr} IN ({binds})"
            limit = len(params)
        sql += f" GROUP BY {expr} HAVING COUNT(DISTINCT {quote(title)}) = 1"
        sql = self.db._oracle_limit_sql(sql, limit) if oracle else f"{sql} LIMIT {limit}"
        return {str(r["CODE"]): str(r["TITLE"]) for r in self.db._run_select(sql, params, limit)
                if r["CODE"] is not None and r["TITLE"] is not None}

    def mapping(self, name, codes=None):
        spec = self.columns.get(name) or {}
        if name not in self.maps or codes:
            values = self.lookup(spec["lookup"], codes) if spec.get("lookup") else {}
            values.update(spec.get("values") or {})
            self.maps[name] = values
        return self.maps[name]

    def context(self):
        entries = []
        words = set(re.findall(r"\w+", self.prompt))
        def score(s):
            return len(words.intersection(re.findall(r"\w+", s.casefold())))
        for c in self.table["column_meta"]:
            name = c["name"]
            doc = self.columns.get(name) or {}
            desc = doc.get("description") or c.get("comment")
            if doc or desc:
                relevance = score(name + " " + str(desc))
                if any(str(v).casefold() in self.prompt for v in (doc.get("values") or {}).values()):
                    relevance += 2
                entries.append((relevance, name, desc, doc))
        result = {"table": self.table["name"], "description": str(self.docs.get("description") or "")[:800], "columns": {}}
        lookups = 0
        for _, name, desc, doc in sorted(entries, key=lambda x: -x[0]):
            entry = {"meaning": str(desc or "")[:350]}
            if doc.get("lookup"):
                entry["lookup"] = doc["lookup"]
                lookups += 1
            values = self.mapping(name) if lookups <= 4 or not doc.get("lookup") else doc.get("values", {})
            if values:
                ranked = sorted(values, key=lambda k: -score(k + " " + values[k]))
                entry["codes"] = {k: values[k][:120] for k in ranked[:12]}
            result["columns"][name] = entry
            if len(compact(result)) > 4000:
                del result["columns"][name]
                break
        for other in self.related[:3]:
            if len(compact(result)) + len(compact(other)) < 5000:
                result.setdefault("related", []).append(other)
        return compact(result)

    def filters(self, items):
        for f in items:
            if f["op"] not in ("eq", "neq", "in") or f["column"] not in self.columns:
                continue
            labels = self.mapping(f["column"])
            def code(v):
                if str(v) in labels:
                    return v
                matches = [k for k, label in labels.items() if label.casefold() == str(v).casefold()]
                if len(matches) > 1:
                    raise ValueError("Ambiguous label. Choose a specific code.")
                return matches[0] if matches else v
            value = f["value"]
            f["value"] = [code(v) for v in value] if isinstance(value, list) else code(value)
        return items

    def paired_titles(self, key, codes):
        """Only infer a title for an unambiguous local pair or a single-column FK."""
        if not key or key not in self.table["columns"]:
            return {}
        stem = re.sub(r"(?i)(?:[ _]?(?:code|id|key))$", "", key).strip().casefold()
        names = {f"{stem}{sep}{suffix}".strip() for sep in ("", "_", " ")
                 for suffix in ("name", "title", "label", "caption")}

        def titles(table, choices):
            return [c["name"] for c in table["column_meta"] if c["name"].casefold() in choices
                    and not c.get("is_numeric") and not c.get("is_lob")]

        table = self.table
        candidates = titles(table, names)
        if not candidates:
            links = [fk for fk in table.get("foreign_keys", []) if fk["columns"] == [key]
                     and len(fk["references"]) == 1 and fk["references"][0]]
            if len(links) != 1:
                return {}
            table = self.db._resolve_table(links[0]["table"])
            key = links[0]["references"][0]
            candidates = titles(table, names | {"name", "title", "label", "caption"})
        if len(candidates) != 1 or key not in table["columns"]:
            return {}
        return self.lookup({"table": table["name"], "key": key, "title": candidates[0]}, codes)

    def display_map(self, key, codes, mode):
        mapping = self.mapping(key, codes)
        missing = [v for v in codes if v not in mapping]
        if missing and mode in ("label", "both") and not self.columns.get(key, {}).get("lookup"):
            mapping = {**self.paired_titles(key, missing), **mapping}
        return mapping

    def decorate(self, chart, config):
        if not chart:
            return
        mode = config.get("label_mode") or "auto"
        chart["label_mode"] = mode
        # Changing the annotation must never turn names on an axis back into IDs.
        groups = chart.get("group_columns")
        if groups and chart.get("matrix_rows"):
            rows = chart["matrix_rows"]
            maps = [self.display_map(g, [str(r[g]) for r in rows], mode) for g in groups]
            chart["display_rows"] = [
                {**r, **{g: m.get(str(r[g]), str(r[g])) for g, m in zip(groups, maps)}} for r in rows]
            chart["labels"] = [" × ".join(r[g] for g in groups) for r in chart["display_rows"]]
            chart["primary_labels"] = [maps[0].get(v, v) for v in chart.get("primary_labels", [])]
            for series in chart.get("series", []):
                series["name"] = maps[1].get(series["name"], series["name"])
        elif chart.get("labels"):
            labels = list(map(str, chart["labels"]))
            mapping = self.display_map(chart.get("label_key"), labels, mode)
            chart["labels"] = [mapping.get(v, v) for v in labels]
