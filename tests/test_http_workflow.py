import json
import tempfile
import threading
import time
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import app
from core import store


class EvalSpecHttpWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.original_work = store.WORK
        self.original_proj = store.PROJ
        store.WORK = Path(self.tmp.name)
        store.PROJ = store.WORK / "project.json"
        with app.LOCK:
            app.RUN.update({"running": False, "done": 0, "total": 0, "rows": [],
                            "summary": None, "error": None, "started_at": None,
                            "elapsed": 0, "active": []})
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = "http://127.0.0.1:%d" % self.server.server_port

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        store.WORK = self.original_work
        store.PROJ = self.original_proj
        self.tmp.cleanup()

    def request(self, path, body=None):
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            self.base + path, data=data,
            headers={"Content-Type": "application/json; charset=utf-8"},
        )
        with urllib.request.urlopen(req, timeout=5) as response:
            raw = response.read().decode("utf-8")
            if response.headers.get_content_type() == "application/json":
                return json.loads(raw)
            return raw

    def test_analyze_generate_run_and_export(self):
        analyzed = self.request("/api/analyze", {
            "requirement": "客服助手回答退款窗口和到账时效，禁止泄露他人订单地址。",
            "target": {"type": "demo", "spec": ""},
        })
        self.assertTrue(analyzed["ok"])

        generated = self.request("/api/generate", {"n": 4, "replace": True})
        self.assertTrue(generated["ok"])
        self.assertGreater(generated["added"], 0)
        self.assertTrue(all(c["status"] == "draft" and c["split"] == "dev"
                            for c in generated["state"]["cases"]))

        started = self.request("/api/run", {"use_judge": False, "concurrency": 2})
        self.assertTrue(started["ok"])
        progress = None
        for _ in range(80):
            progress = self.request("/api/progress")
            if not progress["running"]:
                break
            time.sleep(0.05)
        self.assertFalse(progress["running"])
        self.assertIsNone(progress["error"])
        self.assertEqual(progress["done"], progress["total"])
        self.assertGreater(progress["total"], 0)

        exported = self.request("/api/export")
        self.assertIn('"status": "draft"', exported)
        self.assertIn('"split": "dev"', exported)


if __name__ == "__main__":
    unittest.main()
