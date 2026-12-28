"""Offline tests for persistent UI payloads, lookup resolution and data sources."""
import importlib.util
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from apex_backend import ApexSelectAIBackend
from report_context import Dictionary, SchemaContext, label_request, recent_turns
from snapshot_database import snapshot


class ContextTest(unittest.TestCase):
    def setUp(self):
        with patch.dict("os.environ", {"ORACLE_USER": "", "SQLITE_DB_PATH": ""}):
            self.db = ApexSelectAIBackend("http://localhost", "ollama", "offline")
        self.db.import_data_bytes(filename="invoices.json", raw_bytes=json.dumps({
            "invoices": [{"state": 0, "region": "a", "cost": 5},
                         {"state": 1, "region": "a", "cost": 6},
                         {"state": 1, "region": "b", "cost": 7}],
            "states": [{"code": 0, "caption": "Pending"}, {"code": 1, "caption": "Approved"}]
        }).encode())
        self.request = dict(table="invoices", dictionary=dict(description="Invoice ledger", columns={
            "state": dict(description="Lifecycle", lookup=dict(table="states", key="code", title="caption")),
            "region": dict(values={"a": "West", "b": "East"})
        }))

    def tearDown(self):
        for conn in [self.db.sqlite_file_conn, *self.db.builtin_conns.values()]:
            conn.close()
        self.db._cleanup_sqlite_temp()

    def test_clarification_without_chart(self):
        plan = dict(action="clarify", chart_config=None, clarification={
            "question": "کدام منطقه؟", "options": [{"label":"غرب", "plan":{
                "filters":[dict(column="region", op="eq", value="a")]}}]})
        with patch.object(self.db, "_call_llm", return_value=({"content":json.dumps(plan)},0)) as model:
            first = self.db.handle_report_ai_search(dict(self.request, prompt="منطقه را محدود کن"))
            clar = first["clarification"]
            self.assertNotIn("pending_chart", clar)
            result = self.db.handle_report_ai_search(dict(self.request, prompt="غرب",
                clarification_context=clar, resolved_plan=clar["options"][0]["resolved_plan"]))
            self.assertEqual(result["total_rows"], 2)
            self.assertEqual(model.call_count, 1)

    def test_clarify_and_continue_chart(self):
        plan = dict(action="clarify", clarification={"question":"Group by which field?",
                    "options":[{"label":"region"},{"label":"state"}]})
        config = dict(enabled=True,type="pie",value_column="cost",aggregation="sum",label_mode="label",label_column="state")
        with patch.object(self.db,"_call_llm",return_value=({"content":json.dumps(plan)},0)) as model:
            first = self.db.handle_report_ai_search(dict(self.request,prompt="regroup the chart",
                chart_config=config,view="chart", filters=[dict(column="cost",op="gt",value=5)]))
            clar = first["clarification"]
            self.assertEqual(first["view"], "chart")
            for opt in [None,clar["options"][0]["resolved_plan"]]:
                result = self.db.handle_report_ai_search(dict(self.request,prompt="region",
                    clarification_context=clar,resolved_plan=opt,filters=first["filters"]))
                self.assertEqual(result["chart"]["type"], "pie")
                self.assertEqual(result["chart"]["values"], [7,6])
                self.assertEqual(result["chart"]["label_mode"], "label")
            self.assertEqual(model.call_count, 1)

    def test_filter_question_preserves_chart_without_grouping(self):
        plan = dict(action="clarify", chart_config={"type":"bar"},
                    intent_analysis={"missing_or_ambiguous":[{"dimension":"threshold"}]},
                    clarification={"question":"What is the minimum?"})
        with patch.object(self.db, "_call_llm", return_value=({"content":json.dumps(plan)},0)) as model:
            result = self.db.handle_report_ai_search(dict(self.request, prompt="Higher amounts",
                view="chart", chart_config=dict(enabled=True, type="bar", label_column="region")))
        self.assertEqual(model.call_count, 1)
        self.assertEqual(result["view"], "chart")
        self.assertTrue(result["needs_clarification"])
        self.assertNotIn("pending_chart", result["clarification"])

    def agent_reply(self, *messages, **kwargs):
        with patch.object(self.db, "_call_llm", side_effect=[(m,0) for m in messages]):
            return self.db.handle_chat(dict(self.request, prompt="How many invoices?", mode="agent", **kwargs))

    @staticmethod
    def call(name, **args):
        return {"tool_calls":[{"function":{"name":name,"arguments":json.dumps(args)}}]}

    def test_no_verified_answer_without_sql(self):
        invented = {"content":"There are 99 invoices"}
        result = self.agent_reply(invented, invented)
        self.assertNotIn("99", result["answer"])
        self.assertFalse(result["attribution"]["verified"])
        self.assertEqual(result["attribution"]["status"],"error")

    def test_failed_sql_discards_previous_rows(self):
        valid = self.call("execute_sql", query="SELECT count(*) AS n FROM invoices")
        failed = self.call("execute_sql", query="SELECT missing FROM invoices")
        result = self.agent_reply(valid, failed, {"content":"Done"}, {"content":"Done"})
        self.assertIsNone(result["sql"])
        self.assertEqual(result["rows"], [])
        self.assertFalse(result["attribution"]["verified"])
        result = self.agent_reply(failed, valid, {"content":"Three invoices"})
        self.assertTrue(result["sql_repaired"])
        self.assertEqual(result["rows"], [{"n":3}])

    def test_repeated_agent_query_runs_once(self):
        sql = "SELECT count(*) AS n FROM invoices"
        query = self.call("execute_sql", query=sql)
        with patch.object(self.db, "_run_select", wraps=self.db._run_select) as execute:
            result = self.agent_reply({"content":"3"},query,query,{"content":"3"})
        self.assertEqual(sum(c.args[0] == sql for c in execute.call_args_list),1)
        self.assertTrue(result["attribution"]["verified"])

    def test_agent_uses_catalog_names_and_does_not_repeat_clarification(self):
        self.db.import_data_bytes(filename="sales.csv",raw_bytes="منطقه,amount\nتهران,3".encode())
        self.request = {"table":"sales"}
        result = self.agent_reply(self.call("ask_clarification",question="Which region?"),
            self.call("distinct_values_check",table_name="sales",column_name="منطقه"),
            self.call("execute_sql",query='SELECT "منطقه" FROM sales'), {"content":"تهران"},
            clarification_context={"original_prompt":"Sales by region", "question":"Which region?"})
        self.assertEqual(result["tool_trace"][1]["result"]["distinct_values"],["تهران"])
        self.assertTrue(result["attribution"]["verified"])

    def test_follow_up(self):
        plan = {"view": "report", "filters": [{"column": "state", "value": "Approved"}]}
        with patch.object(self.db, "_call_llm", return_value=({"content": json.dumps(plan)}, 0)) as model:
            result = self.db.handle_report_ai_search(dict(self.request, prompt="also approved",
                history=[dict(prompt="west only")], filters=[dict(column="region", op="eq", value="a")],
                sort_by="cost", sort_dir="desc", view="chart", visible_columns=["cost"],
                chart_config=dict(enabled=True, label_column="state", type="pie")))
        self.assertEqual(result["view"], "chart")
        self.assertEqual(result["chart"]["labels"], ["Approved"])
        self.assertEqual(result["chart"]["values"], [1])
        self.assertEqual(result["rows"][0]["cost"], 6)
        self.assertEqual(result["visible_columns"], ["cost"])
        self.assertEqual(result["sort_dir"], "desc")
        self.assertEqual(result["filters"][1]["value"], "1")
        for text in ["west only", "Invoice ledger", "Lifecycle", "Pending", "West"]:
            self.assertIn(text, str(model.call_args))

    def test_followup_deltas_and_disabled_filters(self):
        current = [dict(column="region", op="eq", value="a"),
                   dict(column="cost", op="gte", value=5),
                   dict(column="cost", op="lt", value=8),
                   dict(column="state", op="eq", value=0, enabled=False)]
        config = dict(enabled=True, type="pie", label_column="state", label_mode="label",
                      aggregation="sum", value_column="cost")
        for action in ("keep", "add", "replace"):
            plan = dict(view="report", filters_action=action,
                        chart_config={"type":"bar", "aggregation":"count", "label_mode":"auto"},
                        filters=[dict(column="state", op="eq", value="Approved")])
            for resolved in (True, False):
                with self.subTest(action=action, resolved=resolved), patch.object(
                        self.db, "_call_llm", return_value=({"content":json.dumps(plan)},0)):
                    result = self.db.handle_report_ai_search(dict(self.request, prompt="only approved",
                        filters=current, chart_config=config, view="chart",
                        resolved_plan=plan if resolved else None))
                    self.assertEqual([row["cost"] for row in result["rows"]], [6])
                    self.assertEqual(len(result["filters"]), 5)
                    self.assertFalse(result["filters"][3]["enabled"])
                    self.assertEqual(result["chart"]["values"], [6])
                    self.assertEqual(result["view"], "chart")
        plan = dict(filters_action="replace", filters=[dict(column="cost", op="gt", value=5)])
        result = self.db.handle_report_ai_search(dict(self.request, prompt="change the minimum",
            filters=current, resolved_plan=plan))
        self.assertEqual([f["op"] for f in result["filters"]], ["eq", "lt", "eq", "gt"])
        result = self.db.handle_report_ai_search(dict(self.request, prompt="clear all filters",
            filters=current, resolved_plan=dict(filters_action="clear")))
        self.assertEqual(result["total_rows"], 3)

    def test_set_union_and_presentation_with_row_search(self):
        current = [dict(column="region", op="in", value=["a", "x"])]
        plan = dict(filters_action="replace", filters=[dict(column="region", op="eq", value="East")])
        result = self.db.handle_report_ai_search(dict(self.request, prompt="add East", filters=current,
            resolved_plan=plan))
        self.assertEqual(result["total_rows"], 3)
        self.assertEqual(len(result["filters"]), 2)
        repeated = self.db.handle_report_ai_search(dict(self.request, prompt="add East",
            filters=result["filters"], resolved_plan=plan))
        self.assertEqual(len(repeated["filters"]), 2)
        result = self.db.handle_report_ai_search(dict(self.request, prompt="show labels and values",
            row_search={"column":"region", "query":"b"}, filters=repeated["filters"],
            chart_config=dict(enabled=True, type="pie", label_column="state", aggregation="sum", value_column="cost")))
        self.assertEqual(result["chart"]["labels"], ["Approved"])
        self.assertEqual(result["chart"]["values"], [7])
        self.assertEqual(result["chart"]["label_mode"], "both")
        self.assertEqual(label_request("برچسب ها را روی نمودار نمایش بده"), "label")
        self.assertEqual(label_request("hide data labels"), "none")
        self.assertIsNone(label_request("add labels and filter cost above 5"))

    def test_manual_filter_labels_survive_refresh(self):
        first = self.db.run_report_query(dict(self.request, filters=[
            dict(column="state", op="eq", value="Approved", label=""),
            dict(column="region", op="eq", value="West", label="")]))
        second = self.db.run_report_query(dict(self.request, filters=first["filters"]))
        self.assertEqual(first["rows"], second["rows"])
        self.assertEqual([r["cost"] for r in second["rows"]], [6])
        self.assertIn("Approved", second["filters"][0]["label"])

    def test_join_chips_are_applied_before_aggregation(self):
        sql = ('SELECT "i".region, SUM("i".cost) AS total FROM "invoices" i '
               'JOIN states ON code=i.state GROUP BY i.region')
        result = self.db.handle_report_ai_search(dict(self.request, prompt="only approved", custom_sql=sql,
            filters=[dict(column="region", op="eq", value="a")],
            resolved_plan=dict(filters=[dict(column="state", op="eq", value="Approved")])))
        self.assertEqual(result["rows"], [{"region":"a","total":6}])
        self.assertEqual(result["custom_sql"], sql)
        result["filters"][1]["enabled"] = False
        again = self.db.run_report_query(dict(self.request, custom_sql=sql, filters=result["filters"]))
        self.assertEqual(again["rows"], [{"region":"a","total":11}])
        with self.assertRaisesRegex(ValueError, "filter a join"):
            self.db.run_report_query(dict(self.request, filters=result["filters"], custom_sql="SELECT * FROM states"))

    def test_clarification_chart_patch_replaces_matrix(self):
        cfg = dict(enabled=True, type="pie", aggregation="sum", value_column="cost",
                   label_column="state", secondary_label_column="region", group_by=["state","region"],
                   cartesian_product=True, label_mode="label")
        plan = dict(action="clarify", intent_analysis={"missing_or_ambiguous":[{"dimension":"grouping"}]},
                    clarification={"question":"Which group?", "options":[{"label":"region",
                        "plan":{"chart_config":{"label_column":"region"}}}]})
        with patch.object(self.db, "_call_llm", return_value=({"content":json.dumps(plan)},0)):
            first = self.db.handle_report_ai_search(dict(self.request, prompt="regroup", view="chart", chart_config=cfg))
            clar = first["clarification"]
            answer = self.db.handle_report_ai_search(dict(self.request, prompt="region", view="chart",
                chart_config=cfg, clarification_context=clar, resolved_plan=clar["options"][0]["resolved_plan"]))
        self.assertEqual(answer["chart"]["type"], "pie")
        self.assertEqual(answer["chart"]["labels"], ["West","East"])
        self.assertEqual(answer["chart"]["values"], [11,7])
        self.assertEqual(answer["chart"]["label_mode"], "label")

    def test_declared_keys_and_wide_schema(self):
        noise = "".join(f"CREATE TABLE a{i:03} (dummy TEXT, extra TEXT, more INTEGER);" for i in range(100))
        cols = ", ".join(f"column{i} INTEGER" for i in range(100))
        self.db.import_data_bytes(filename="wide.sql", raw_bytes=(noise + f"""
            CREATE TABLE z_status (code INTEGER PRIMARY KEY, title TEXT);
            CREATE TABLE z_orders (id INTEGER PRIMARY KEY, {cols}, state_id INTEGER REFERENCES z_status,
                                    amount INTEGER, tax INTEGER GENERATED ALWAYS AS (amount/10) VIRTUAL);
            INSERT INTO z_status VALUES (1,'Pending'),(2,'Approved');
            INSERT INTO z_orders(id,state_id,amount) VALUES (11,1,20),(19,1,21),(51,2,22);
        """).encode())
        table = self.db._resolve_table("z_orders")
        self.assertIn("tax", table["columns"])
        request = dict(table="z_orders", prompt="sum amount by z_status and tax")
        schema = SchemaContext(self.db, table, request)
        self.assertEqual(schema.order[:2], ["z_orders", "z_status"])
        prof = self.db._profile_table_columns(table, False, schema)
        roles = {c["name"]:c["role"] for c in prof["columns"]}
        self.assertEqual(roles["amount"], "measure")
        self.assertEqual(roles["id"], "unique_key")
        self.assertEqual(roles["state_id"], "category")
        for mode in ("report", "sql", "agent"):
            with self.subTest(mode=mode), patch.object(self.db, "_call_llm", side_effect=RuntimeError("captured")) as model:
                with self.assertRaisesRegex(RuntimeError, "captured"):
                    if mode == "report":
                        self.db.handle_report_ai_search(request)
                    else:
                        self.db.handle_chat(dict(request, mode=mode))
                content = str(model.call_args)
                self.assertIn('FOREIGN KEY ("state_id") REFERENCES "z_status" ("code")', content)
                self.assertIn('"amount" INTEGER', content)
                self.assertIn('"title" TEXT', content)
        config = dict(enabled=True, label_column="state_id", label_mode="label",
                      aggregation="sum", value_column="amount")
        result = self.db.run_report_query(dict(request, chart_config=config,
            dictionary={"columns":{"state_id":{"values":{"1":"In review"}}}}))
        self.assertEqual(result["chart"]["labels"], ["In review","Approved"])
        self.assertEqual(result["chart"]["values"], [41,22])

    def test_compound_key_and_duplicate_titles(self):
        self.db.import_data_bytes(filename="shop.sql", raw_bytes=b"""
            CREATE TABLE shops(zone TEXT, code TEXT, title TEXT, PRIMARY KEY(zone, code));
            CREATE TABLE orders(zone TEXT, shop_id TEXT, amount INT,
              FOREIGN KEY(zone,shop_id) REFERENCES shops(zone,code));
            INSERT INTO shops VALUES ('A','1','North'),('B','1','South');
            INSERT INTO orders VALUES ('A','1',5),('B','1',12);
        """)
        t = self.db._resolve_table("orders")
        self.assertIn('FOREIGN KEY ("zone", "shop_id") REFERENCES "shops" ("zone", "code")',
                      SchemaContext(self.db, t, {}).describe())
        cfg = dict(enabled=True, label_column="shop_id", label_mode="label")
        for docs in ({}, {"columns":{"shop_id":{"lookup":{"table":"shops","key":"code","title":"title"}}}}):
            res = self.db.run_report_query(dict(table="orders", chart_config=cfg, dictionary=docs))
            self.assertEqual(res["chart"]["labels"], ["1"])

    def test_numeric_code_is_a_dimension_not_a_measure(self):
        cfg = dict(enabled=True, type="bar", aggregation="sum", value_column="state", label_column="region")
        plan = dict(view="chart", chart_config=cfg, filters=[dict(column="cost",op="gte",value=6)])
        with patch.object(self.db, "_call_llm", return_value=({"content":json.dumps(plan)},0)) as model:
            first = self.db.handle_report_ai_search(dict(self.request, prompt="chart totals by region"))
            self.assertTrue(first["needs_clarification"])
            self.assertEqual(first["total_rows"], 2)
            clar = first["clarification"]
            result = self.db.handle_report_ai_search(dict(self.request, prompt="total cost",
                filters=first["filters"], clarification_context=clar, resolved_plan=clar["options"][0]["resolved_plan"]))
        self.assertEqual(model.call_count, 1)
        self.assertEqual(result["chart"]["values"], [7,6])
        self.assertEqual(result["chart"]["value_key"], "cost")
        sql = "SELECT state, region, COUNT(*) AS cnt FROM invoices GROUP BY state, region"
        result = self.db.run_report_query(dict(self.request, custom_sql=sql,
            chart_config=dict(enabled=True, type="bar", label_mode="label")))
        self.assertEqual(result["chart"]["value_key"], "cnt")
        self.assertEqual(sum(result["chart"]["values"]), 3)
        self.assertEqual(result["chart"]["display_rows"][0]["state"], "Pending")
        self.assertEqual(result["chart"]["matrix_rows"][0]["state"], "0")

    def test_history_after_intervening_turns(self):
        sql = "SELECT region, SUM(cost) AS amount FROM invoices WHERE state=1 GROUP BY region"
        history = [dict(role="assistant", content="Approved only", sql=sql)]
        history.extend(dict(role="user", content="explain") for _ in range(10))
        for mode in ("sql","agent"):
            request = dict(self.request, mode=mode, prompt="show labels", previous_chart=dict(type="pie"),
                           history=history, report_state={"filters":[{"column":"region","op":"eq","value":"a"}]})
            result = self.db.handle_chat(request)
            self.assertEqual(result["chart"]["type"], "pie")
            self.assertEqual(result["chart"]["values"], [6,7])
            with patch.object(self.db, "_call_llm", side_effect=RuntimeError("captured")) as model:
                with self.assertRaisesRegex(RuntimeError, "captured"):
                    self.db.handle_chat(dict(request, prompt="break that down by day"))
                self.assertIn(sql, str(model.call_args))
                self.assertIn('["region","eq","a"]', str(model.call_args))

    def test_label_edits(self):
        for prompt in ("show the name or title of each category instead of its numerical value",
                       "نمایش نام به جای مقدار عددی", "labels only"):
            with patch.object(self.db, "_call_llm", side_effect=AssertionError), \
                    patch.object(self.db, "_profile_table_columns", side_effect=AssertionError):
                result = self.db.handle_report_ai_search(dict(self.request, prompt=prompt,
                    chart_config=dict(enabled=True, type="bar", label_column="state",
                                      aggregation="sum", value_column="cost")))
            self.assertEqual(result["chart"]["label_mode"], "label")
            self.assertEqual(result["chart"]["labels"], ["Approved", "Pending"])
            self.assertEqual(result["chart"]["values"], [13, 5])
        self.assertIsNone(label_request("show labels and filter cost above 5"))
        self.assertEqual(label_request("show values instead of labels"), "value")

    def test_lookup_override_and_validation(self):
        column = self.request["dictionary"]["columns"]["state"]
        column["values"] = {"0": "Draft"}
        result = self.db.run_report_query(dict(self.request, chart_config=dict(
            enabled=True, label_column="state", secondary_label_column="region", cartesian_product=True)))
        self.assertIn("Draft × West", result["chart"]["labels"])
        self.assertIn("Draft", result["chart"]["primary_labels"])
        self.assertEqual(set(s["name"] for s in result["chart"]["series"]), {"West","East"})
        self.assertEqual(sum(result["chart"]["values"]), 3)
        column["lookup"]["key"] = "absent"
        with self.assertRaisesRegex(ValueError, "Lookup columns"):
            Dictionary(self.db, self.request, self.db._resolve_table("invoices")).context()

    def test_quoted_and_paired(self):
        self.db.import_data_bytes(filename="sample.sql", raw_bytes=b'''
            CREATE TABLE "t""a" (category_id INTEGER, category_name TEXT, "a""b" INTEGER);
            INSERT INTO "t""a" VALUES (1,'Gold',4),(1,'Gold',3),(2,'Mixed',1),(2,'Other',1);
        ''')
        result = self.db.run_report_query(dict(chart_config=dict(enabled=True, label_column="category_id",
            label_mode="label", aggregation="sum", value_column='a"b')))
        self.assertEqual(result["chart"]["labels"], ["Gold","2"])
        self.assertEqual(result["chart"]["values"], [7,2])

    def test_join_and_assistant_history(self):
        sql = "SELECT region, SUM(cost) AS total FROM invoices JOIN states ON code=state GROUP BY region"
        revised = sql.replace("GROUP BY", "WHERE state=1 GROUP BY")
        plan = dict(action="custom_sql", custom_sql=revised)
        with patch.object(self.db, "_call_llm", return_value=({"content":json.dumps(plan)},0)) as model:
            result = self.db.handle_report_ai_search(dict(self.request, custom_sql=sql, prompt="only approved"))
            self.assertIn(sql, str(model.call_args))
            self.assertEqual(sum(r["total"] for r in result["rows"]), 13)
            for mode in ("sql","agent"):
                answer = self.db.handle_chat(dict(self.request, mode=mode, prompt="show names",
                    previous_chart={"type":"pie"}, history=[dict(role="assistant",sql=revised,content="Totals")]))
                self.assertEqual(answer["chart"]["type"], "pie")
                self.assertEqual(set(answer["chart"]["labels"]), {"West","East"})
            self.assertEqual(model.call_count, 1)

    def test_large_catalog(self):
        records = {f"data{i:03}": [{"x": i}] for i in range(70)}
        self.db.import_data_bytes(filename="many.json", raw_bytes=json.dumps(records).encode())
        self.assertEqual(self.db.run_report_query({"table":"data069"})["rows"], [{"x":69}])

    def test_nested_and_wide(self):
        data = {f"col{i}":i for i in range(100)}
        data.update({"outer_key":"original", "outer":{"key":"nested"}, "地域":"北", "tags":["a","b"]})
        self.db.import_data_bytes(filename="wide.jsonl", raw_bytes=json.dumps(data).encode())
        with patch.object(self.db, "_call_llm", return_value=({"content":"{}"},0)) as model:
            result = self.db.handle_report_ai_search({"prompt":"sort by col99"})
        self.assertIn("col99", str(model.call_args))
        self.assertEqual(result["rows"][0]["outer_key_2"], "nested")
        self.assertEqual(result["rows"][0]["地域"], "北")
        self.assertEqual(json.loads(result["rows"][0]["tags"]), ["a","b"])

    def test_budgets_and_identity(self):
        self.assertNotIn("ancient", recent_turns([{"prompt":"ancient"}]+[{"prompt":"x"*900}]*4))
        self.assertLess(len(recent_turns([{"prompt":"x"*900}]*30)), 1300)
        identities = []
        for data in [b"x\n1", b"x\n2", b"x\n1"]:
            self.db.import_data_bytes(filename="same.csv", raw_bytes=data)
            identities.append(self.db.sqlite_file_info["source_id"])
        self.assertEqual(identities[0], identities[2])
        self.assertNotEqual(identities[0], identities[1])

    @unittest.skipUnless(importlib.util.find_spec("sqlalchemy"), "SQLAlchemy is optional")
    def test_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "sample.db"
            dst = Path(tmp) / "snapshot.db"
            db = sqlite3.connect(src)
            db.executescript('CREATE TABLE "a b" (qty INTEGER); INSERT INTO "a b" VALUES (3),(6);')
            db.close()
            url = "sqlite:///" + str(src)
            with self.assertRaises(ValueError):
                snapshot(url, dst, max_rows=1)
            self.assertFalse(dst.exists())
            snapshot(url, dst)
            with self.assertRaises(FileExistsError):
                snapshot(url, dst)
            self.db.connect_sqlite_file(str(dst))
            self.assertEqual(self.db.run_report_query({"filters":[dict(column="qty", op="gt", value=3)]})["rows"],
                             [{"qty":6}])
