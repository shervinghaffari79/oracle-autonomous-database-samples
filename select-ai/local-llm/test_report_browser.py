"""Optional offline integration test. Requires Playwright and installed Chrome."""
import json
import threading
import unittest
from unittest.mock import patch

import openai_auth_proxy as proxy
from apex_backend import ApexSelectAIBackend

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


@unittest.skipUnless(sync_playwright, "Install playwright and Chrome for browser checks")
class BrowserTest(unittest.TestCase):
    def test_resume_chart(self):
        with patch.dict("os.environ", {"ORACLE_USER": "", "SQLITE_DB_PATH": ""}):
            backend = ApexSelectAIBackend("http://localhost", "ollama", "offline")
        backend.import_data_bytes(filename="orders.csv", raw_bytes=b"status,amount\n1,5\n2,10\n1,6\n")
        for conn in [backend.sqlite_file_conn, *backend.builtin_conns.values()]:
            self.addCleanup(conn.close)
        server = proxy.ThreadedHTTPServer(("127.0.0.1", 0), proxy.OpenAIAuthProxyHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        plan = dict(view="chart", chart_config=dict(type="pie", label_column="status",
                                                    aggregation="sum", value_column="amount"))
        edits = [plan, dict(view="report", filters=[dict(column="amount", op="gt", value=5)])]
        with patch.object(proxy, "_APEX_BACKEND", backend), patch.object(proxy, "API_KEY", ""), \
                patch.object(backend, "_call_llm", side_effect=[({"content":json.dumps(t)}, 0) for t in edits]) as model, \
                sync_playwright() as pw:
            browser = pw.chromium.launch(channel="chrome", headless=True)
            page = browser.new_page()
            page.route("https://**/*", lambda route: route.abort())
            page.set_default_timeout(5000)
            errors = []
            page.on("pageerror", lambda err: errors.append(str(err)))
            page.goto(f"http://127.0.0.1:{server.server_port}/")
            page.wait_for_function("state.lastResult?.rows.length === 3")
            page.click("#docs-btn")
            page.fill("#purpose", "Invoices")
            page.locator(".definition summary").first.click()
            page.locator(".definition input").first.fill("Order status")
            page.locator(".definition textarea").first.fill("1 = Ready\n2 = Sent")
            page.click("#docs-form .primary")

            def ask(text):
                page.fill("#search-input", text)
                with page.expect_response("**/report/ai_search") as response:
                    page.click("#search-run-btn")
                self.assertEqual(response.value.status, 200, response.value.text())
                page.wait_for_function("!state.busy")

            ask("pie chart of total amount by status")
            ask("show labels instead of values")
            self.assertEqual(model.call_count, 1)
            self.assertIn("Invoices", str(model.call_args))
            self.assertEqual(page.evaluate("state.lastResult.chart.labels"), ["Ready","Sent"])
            self.assertEqual(page.evaluate("state.view"), "chart")
            svg = page.evaluate("buildChartSvg(state.lastResult.chart,700,350)")
            self.assertIn(">Ready</text>", svg)
            self.assertNotIn("Ready -", svg)
            page.reload()
            page.wait_for_function("state.lastResult?.rows.length === 3")
            page.click("#history-btn")
            page.click("#threads .definition summary")
            page.click("#threads .primary")
            page.wait_for_function("state.lastResult?.chart?.label_mode === 'label'")
            ask("only amounts above five")
            self.assertIn("pie chart of total", str(model.call_args))
            self.assertEqual(page.evaluate("state.lastResult.chart.values"), [10,6])
            self.assertEqual(page.evaluate("state.view"), "chart")
            for kind in ["bar","horizontalBar","line","pie","doughnut","polarArea","radar","scatter","bubble"]:
                svg = page.evaluate("""type => {
                    const chart = {...state.lastResult.chart, type};
                    drawChartOnCanvas(document.createElement("canvas"), chart, 700, 350, 1);
                    return buildChartSvg(chart,700,350);
                }""",kind)
                self.assertIn("Ready", svg, kind)
            # Check the mark itself, not just the axis or legend, in both renderers.
            for kind in ["bar","horizontalBar","line","pie","doughnut","polarArea","radar","scatter","bubble"]:
                drawn, svg = page.evaluate("""type => {
                    const chart = {...state.lastResult.chart, type, label_mode:'both'};
                    const canvas = document.createElement('canvas');
                    const ctx = canvas.getContext('2d'), drawn = [];
                    const draw = ctx.fillText.bind(ctx);
                    ctx.fillText = (s,...args) => { drawn.push(String(s)); draw(s,...args); };
                    drawChartOnCanvas(canvas,chart,700,350,1);
                    return [drawn,buildChartSvg(chart,700,350)];
                }""",kind)
                self.assertIn("Ready - 6", drawn, kind)
                self.assertIn(">Ready - 6</text>", svg, kind)
            for kind in ["scatter","bubble"]:
                svg = page.evaluate("""type => buildChartSvg({...state.lastResult.chart,type,
                    label_mode:'value'},700,350)""",kind)
                self.assertNotIn("Ready", svg)
                self.assertIn(">6</text>", svg)

            # Column search remains a removable constraint while AI edits the chart.
            page.click('#search-pills [data-mode="col:status"]')
            page.fill("#search-input","1")
            page.click("#search-run-btn")
            page.wait_for_function("state.lastResult?.total_rows === 1")
            page.click("#search-pills .ai-pill")
            ask("show labels and values")
            self.assertEqual(page.evaluate("state.lastResult.chart.values"), [6])
            self.assertEqual(page.evaluate("state.lastResult.chart.label_mode"), "both")
            self.assertEqual(page.locator("#chips-bar .filter-chip").count(), 2)
            page.reload()
            page.wait_for_function("state.lastResult?.rows.length === 3")
            page.click("#history-btn")
            page.click("#threads summary")
            page.click("#threads .primary")
            page.wait_for_function("state.lastResult?.chart?.label_mode === 'both'")
            self.assertEqual(page.evaluate("state.lastResult.chart.values"), [6])
            page.locator("#chips-bar .filter-chip").last.locator("button").click()
            page.wait_for_function("state.lastResult?.total_rows === 2")
            self.assertEqual(page.evaluate("state.lastResult.chart.values"), [10,6])
            self.assertEqual(model.call_count, 2)
            page.click("#history-btn")
            page.click("#history-modal > .modal > .modal-actions .primary")
            page.wait_for_function("state.lastResult?.rows.length === 3")
            self.assertEqual(page.evaluate("conversation.turns.length"), 0)
            self.assertEqual(page.evaluate("dictionary().description"), "Invoices")
            page.click("#history-btn")
            page.click("#threads summary")
            page.once("dialog", lambda dialog: dialog.accept())
            page.click("#threads .btn:not(.primary)")
            self.assertEqual(page.locator("#threads summary").count(), 0)
            page.keyboard.press("Escape")
            # A failure leaves the previous page intact. Retry should ask for
            # clarification and the chosen option should need no further LLM call.
            clar = {"action":"clarify","chart_config":None,"clarification":{
                "question":"کدام وضعیت؟","options":[{"label":"آماده","plan":{
                    "filters":[{"column":"status","value":1}]}}]}}
            model.side_effect = [Exception("simulated error"), ({"content":json.dumps(clar)},0)]
            page.set_viewport_size({"width":390,"height":844})
            page.evaluate("setLang('fa')")
            page.fill("#search-input","وضعیت")
            page.click("#search-run-btn")
            page.wait_for_selector("#retry-report")
            self.assertEqual(page.evaluate("state.lastResult.rows.length"), 3)
            page.click("#retry-report")
            page.click(".clarify-opt-btn:first-child")
            page.wait_for_function("!state.busy && state.lastResult.total_rows === 2")
            self.assertEqual(model.call_count,4)
            self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
            page.click("#open-chat-btn")
            page.click("#mode-panel button:last-child")
            page.click(".assistant-start button:first-of-type")
            self.assertTrue(page.input_value("#chat-input"))
            model.side_effect = [Exception("test failure"), ({"content":"پاسخ"},0)]
            page.click("#chat-send-btn")
            page.click(".chat-msg.failed button:first-child")
            page.wait_for_selector(".chat-msg .answer")
            self.assertEqual(page.locator(".chat-msg .answer").inner_text(), "پاسخ")
            self.assertEqual(page.evaluate("state.chatMessages.length"), 2)
            page.click("#mode-panel button:first-child")
            self.assertEqual(page.locator(".chat-msg").count(),0)
            self.assertTrue(page.evaluate("byId('chat-drawer').scrollWidth <= innerWidth"))
            page.keyboard.press("Escape")
            self.assertFalse(page.is_visible("#chat-drawer"))
            self.assertEqual(errors, [])
            browser.close()
