"""Offline tests for persistent UI payloads, lookup resolution and data sources."""
import importlib.util
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from apex_backend import ApexSelectAIBackend
from report_context import Dictionary, label_request, recent_turns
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
