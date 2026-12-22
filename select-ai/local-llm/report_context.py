"""Request-scoped business definitions. Never mutate cached catalog objects."""
import json
import re


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def recent_turns(history):
    return compact([{k: str(h[k])[:limit] for k, limit in
                     (("prompt", 300), ("answer", 180)) if h.get(k)}
                    for h in (history or [])[-4:] if isinstance(h, dict)])


def label_request(prompt):
    """Only short, standalone presentation edits can bypass planning."""
    text = re.sub(r"[.,!?؟،\u200c-]", " ", prompt.casefold()).strip()
    if len(text) > 180:
        return None
    if re.fullmatch(r"(?:show |display |use |switch to |please |the |each |of |category |categories |or |and |"
                    r"chart |data |on |in |as |for |its |their |instead of |rather than |only |"
                    r"numeric |numerical |numbers? |values? |labels? |names? |titles? |"
                    r"نمایش |بده |بدهید |نشان |نام |عنوان |برچسب |به |جای |مقادیر |مقدار |عددی |"
                    r"اعداد |عدد |را |هر |دسته |بندی |روی |نمودار |فقط |ها |\s)+", text + " "):
        if re.search(r"\b(labels?|names?|titles?|نام|عنوان|برچسب)\b", text):
            if re.search(r"(?:instead of|rather than|به جای) (?:the )?(?:labels?|names?|titles?|نام|عنوان|برچسب)", text):
                return "value"
            return "label"
        if re.search(r"\b(values?|numbers?|مقادیر|اعداد)\b", text):
            return "value"
    return None


def quote(identifier):
    return '"' + identifier.replace('"', '""') + '"'


class Dictionary:
    def __init__(self, backend, payload, table):
        self.db = backend
        self.table = table
        self.related = payload.get("related") or []
        self.docs = payload.get("dictionary") or {}
        self.columns = self.docs.get("columns") or {}
        self.maps = {}
        self.prompt = str(payload.get("prompt") or "").casefold()

    def lookup(self, spec, codes=None):
        target = self.db._resolve_table(spec["table"])
        key, title = spec["key"], spec["title"]
        if any(c not in target["columns"] for c in (key, title)):
            raise ValueError("Lookup columns changed. Update the data dictionary.")
        oracle = self.db.oracle_conn is not None
        expr = f"TO_CHAR({quote(key)})" if oracle else f"CAST({quote(key)} AS TEXT)"
        sql = f"SELECT {expr} AS CODE, {quote(title)} AS TITLE FROM {self.db._quote_table(target['name'])}"
        params = []
        limit = 100
        if codes:
            params = list(dict.fromkeys(codes))
            binds = ",".join(f":{i+1}" if oracle else "?" for i in range(len(params)))
            sql += f" WHERE {expr} IN ({binds})"
            limit = len(params)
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
        """Resolve conventional code/title pairs only when each code has one title."""
        if not key or key not in self.table["columns"]:
            return {}
        stem = re.sub(r"(?i)(?:[ _]?(?:code|id))$", "", key).strip().casefold()
        names = {f"{stem}{sep}{suffix}".strip() for sep in ("", "_", " ")
                 for suffix in ("name", "title", "label")}
        candidates = [c["name"] for c in self.table["column_meta"]
                      if c["name"].casefold() in names and not c.get("is_numeric") and not c.get("is_lob")]
        if len(candidates) != 1:
            return {}
        title = quote(candidates[0])
        oracle = self.db.oracle_conn is not None
        expr = f"TO_CHAR({quote(key)})" if oracle else f"CAST({quote(key)} AS TEXT)"
        params = list(dict.fromkeys(codes))
        binds = ",".join(f":{i+1}" if oracle else "?" for i in range(len(params)))
        sql = (f"SELECT {expr} AS CODE, MIN({title}) AS TITLE FROM {self.db._quote_table(self.table['name'])} "
               f"WHERE {expr} IN ({binds}) GROUP BY {expr} HAVING COUNT(DISTINCT {title}) = 1")
        return {str(r["CODE"]): str(r["TITLE"]) for r in self.db._run_select(sql, params, len(params))}

    def decorate(self, chart, config):
        if not chart:
            return
        chart["label_mode"] = config.get("label_mode", "auto")
        if chart["label_mode"] == "value":
            return
        groups = chart.get("group_columns")
        if groups and chart.get("matrix_rows"):
            maps = [self.mapping(g, [str(r[g]) for r in chart["matrix_rows"]]) for g in groups]
            chart["labels"] = [" × ".join(m.get(str(r[g]), str(r[g])) for g, m in zip(groups, maps))
                               for r in chart["matrix_rows"]]
            chart["primary_labels"] = [maps[0].get(v, v) for v in chart.get("primary_labels", [])]
            for series in chart.get("series", []):
                series["name"] = maps[1].get(series["name"], series["name"])
        elif chart.get("labels"):
            labels = list(map(str, chart["labels"]))
            mapping = self.mapping(chart.get("label_key"), labels)
            if not mapping and chart["label_mode"] == "label":
                mapping = self.paired_titles(chart.get("label_key"), labels)
            chart["labels"] = [mapping.get(v, v) for v in labels]
