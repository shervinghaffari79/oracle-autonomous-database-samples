"""Offline tests for the interactive report. Run with python -m unittest test_report_regressions."""
import io
import json
import sqlite3
import unittest
from unittest.mock import Mock, patch

from apex_backend import ApexSelectAIBackend, _json_safe, _infer_chart


class ReportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with patch.dict("os.environ", {"ORACLE_USER": "", "SQLITE_DB_PATH": ""}):
            cls.db = ApexSelectAIBackend("http://localhost", "ollama", "test")

    @classmethod
    def tearDownClass(cls):
        for conn in cls.db.builtin_conns.values():
            conn.close()
        if cls.db.sqlite_file_conn:
            cls.db.sqlite_file_conn.close()
        cls.db._cleanup_sqlite_temp()

    def setUp(self):
        self.db.import_data_bytes(filename="orders.csv", raw_bytes=(
            b"zone,status,amount\nA,new,11\nA,new,12\nA,old,6\nB,new,2\nB,new,3\n"))
        self.filters = [
            dict(column="zone", op="in", value=["A", "B"]),
            dict(column="status", op="in", value=["new", "old"]),
        ]

    def test_four_groups_from_five_orders(self):
        for view in ("report", "chart"):
            plan = dict(view=view, filters=self.filters,
                        chart_config={"type": "bar", "group_by": ["zone"], "cartesian_product": False})
            with patch.object(self.db, "_call_llm", return_value=({"content": json.dumps(plan)}, 0)):
                result = self.db.handle_report_ai_search({"prompt": "Compare counts by zone and status"})
            chart = result["chart"]
            self.assertEqual(len(result["rows"]), 5)
            self.assertEqual(chart["values"], [2, 1, 2, 0])
            self.assertEqual(len(chart["matrix_rows"]), 4)
            self.assertEqual(chart["series"][1]["values"], [1, 0])
            self.assertEqual(chart["cartesian_formula"], "2 × 2 = 4")

    def test_resolved_plan_includes_unobserved_values(self):
        self.filters[0].update(op="eq", value=["A", "C"])
        plan = dict(view="chart", filters=self.filters, chart_config=dict(aggregation="sum", value_column="amount"))
        result = self.db.handle_report_ai_search(dict(prompt="Show totals", resolved_plan=plan))
        self.assertEqual(result["chart"]["values"], [23, 6, 0, 0])

    def test_numeric_groups_and_empty_result(self):
        self.db.import_data_bytes(filename="sample.csv", raw_bytes=b"VALUE,code\n1.0,A\n2.0,B\n")
        config = dict(enabled=True, label_column="VALUE", secondary_label_column="code")
        for values, expected in [([1, 2], [1, 0, 0, 1]), ([5, 6], [0, 0, 0, 0])]:
            result = self.db.run_report_query(dict(chart_config=config, filters=[
                dict(column="VALUE", op="in", value=values), dict(column="code", op="in", value="A,B")]))
            chart = result["chart"]
            self.assertEqual(chart["values"], expected)
            self.assertEqual(chart["matrix_rows"][0]["VALUE"], str(values[0]))

    def test_inferred_count_chart(self):
        data = [{"ZONE": a, "STATUS": b, "CNT": 1} for a, b in [("A","new"), ("A","old"), ("B","new")]]
        chart = _infer_chart(data, "Count by zone and status")
        self.assertEqual(chart["values"], [1, 1, 1, 0])
        self.assertEqual(chart["matrix_rows"][-1]["VALUE"], 0)

    def test_inputs(self):
        conn = sqlite3.connect(":memory:")
        sql = "CREATE TABLE demo (x TEXT); INSERT INTO demo VALUES ('hello');"
        conn.executescript(sql)
        formats = {"csv": b"x\nhello", "tsv": b"x\ty\nhello\t2", "json": b'[{"x":"hello"}]',
                   "jsonl": b'{"x":"hello"}\n', "ndjson": b'{"x":"hello"}\n',
                   "xml": b"<rows><row><x>hello</x></row></rows>", "sql": sql.encode()}
        if hasattr(conn, "serialize"):
            formats.update({ext: conn.serialize() for ext in ("db", "sqlite", "sqlite3")})
        conn.close()
        for ext, data in formats.items():
            with self.subTest(format=ext):
                self.db.import_data_bytes(filename="test."+ext, raw_bytes=data)
                self.assertEqual(self.db.run_report_query({})["rows"][0]["x"], "hello")
        self.db.import_data_bytes(filename="extra.csv", raw_bytes=b"x\nhello")
        self.assertEqual(self.db.import_data_bytes(filename="extra.csv", raw_bytes=b"x\nagain", mode="append")["table_count"], 2)

    def test_workbook(self):
        try:
            from openpyxl import Workbook
        except ImportError:
            self.skipTest("openpyxl needed to generate a test workbook")
        book = Workbook()
        book.active.append(["city", "units"])
        book.active.append(["Oslo", 7])
        stream = io.BytesIO()
        book.save(stream)
        self.db.import_data_bytes(filename="sales.xlsx", raw_bytes=stream.getvalue())
        self.assertEqual(self.db.run_report_query({})["rows"], [{"city": "Oslo", "units": 7}])

    def test_parquet(self):
        try:
            import pyarrow as pa
            import pyarrow.parquet as pq
        except ImportError:
            self.skipTest("PyArrow is optional")
        stream = io.BytesIO()
        pq.write_table(pa.table({"name": ["Sample"], "units": [3]}), stream)
        self.db.import_data_bytes(filename="sales.parquet", raw_bytes=stream.getvalue())
        self.assertEqual(self.db.run_report_query({})["rows"], [{"name": "Sample", "units": 3}])

    def test_late_text_and_invalid_csv(self):
        self.db.import_data_bytes(filename="mixed.csv", raw_bytes=b"x\n" + b"3\n"*500 + b"unknown\n")
        result = self.db.run_report_query({"page": 6, "page_size": 100})
        self.assertEqual(result["rows"][0]["x"], "unknown")
        with self.assertRaisesRegex(ValueError, "Record 2"):
            self.db.import_data_bytes(filename="bad.csv", raw_bytes=b"a,b\n1,2,3\n")

    def test_oracle_metadata_and_pagination(self):
        conn = Mock(version="19.0")
        cur = conn.cursor.return_value
        cur.fetchmany.side_effect = [
            [("ORDERS", 900000, "table")],
            [("ORDERS", "ID", "NUMBER"), ("ORDERS", "DOC", "CLOB"), ("ORDERS", "BIN", "BLOB")],
            [], [], [("ORDERS", "P", "PK_ORD", "ID", None, None, None)], [], [(i,) for i in range(6)]]
        cur.description = [("ID",)]
        with patch.object(self.db, "oracle_conn", conn), patch.object(self.db, "oracle_info", {"user":"ME", "major_version":19}):
            self.db.switch_oracle_schema("HR", "ord")
            query, params = cur.execute.call_args_list[0].args
            self.assertIn("all_views", query)
            self.assertEqual(params, {"owner":"HR", "term":"ord"})
            result = self.db.run_report_query(dict(page_size=5, filters=[dict(column="ID", op="gt", value=0)]))
            self.assertEqual(len(result["rows"]), 5)
            self.assertTrue(result["total_is_lower_bound"])
            self.assertEqual(result["sql"].count(" WHERE "), 1)
            self.assertIn("FETCH FIRST 6 ROWS ONLY", result["sql"])
            self.assertIn("DBMS_LOB.SUBSTR", result["sql"])
            self.assertIn("<BINARY>", result["sql"])
            self.assertEqual(cur.execute.call_count, 5)
            self.assertEqual(self.db._resolve_table("ORDERS")["primary_key"], ["ID"])
            self.db.oracle_info["major_version"] = 11
            self.assertIn("ROWNUM <= 11", self.db._oracle_limit_sql("SELECT ID FROM ORDERS", 6, 5))

    def test_oracle_empty_schema_and_lob(self):
        cur = Mock()
        cur.fetchmany.side_effect = [[], [("HR",)]]
        conn = Mock()
        conn.cursor.return_value = cur
        self.assertEqual(self.db._introspect_oracle_schema(conn,"ME","ME"), ("", [], ["HR"]))
        self.assertIn("user_tables", cur.execute.call_args_list[0].args[0])
        lob = Mock()
        lob.read.side_effect = ValueError("not available")
        self.assertEqual(_json_safe(lob), "<LOB unavailable>")
        lob.read.assert_called_once_with(1, 500)
