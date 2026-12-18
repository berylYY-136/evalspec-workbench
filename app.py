# -*- coding: utf-8 -*-
"""EvalSpec 本地应用：python app.py → 浏览器打开 http://127.0.0.1:8765

只用标准库，不需要装任何东西。
"""
import json
import os
import sys
import threading
import time
import traceback
import webbrowser
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from core import generate, grade, runner, store  # noqa: E402
from core import llm  # noqa: E402

HOST = os.environ.get("EVALSPEC_HOST", "127.0.0.1")
PORT = int(os.environ.get("EVALSPEC_PORT", "8765"))

RUN = {"running": False, "done": 0, "total": 0, "rows": [], "summary": None,
       "error": None, "started_at": None, "elapsed": 0,
       "concurrency": 1, "active": []}
LOCK = threading.Lock()


def _run_one(target, case, use_judge):
    """跑一条用例并判分。返回一行结果，不抛异常。"""
    res = runner.run_case(target, case)
    if res["error"]:
        g = {"passed": False, "score": 0.0, "checks": [],
             "reason": "调用被测系统失败：" + res["error"], "by": "error"}
    else:
        g = grade.grade(case, res["output"], use_judge=use_judge)
    return {"case": case, "output": res["output"], "error": res["error"],
            "ms": res["ms"], "grade": g}


def _run_all(state, use_judge, concurrency=1):
    target = state.get("target") or {}
    cases = [c for c in state.get("cases", []) if c.get("enabled", True)]
    n = len(cases)
    rows = [None] * n
    t0 = time.time()
    conc = max(1, min(8, int(concurrency or 1)))
    pending = list(enumerate(cases))
    live = {}  # future -> (index, case_id)
    try:
        with ThreadPoolExecutor(max_workers=conc) as ex:
            def fill():
                while pending and len(live) < conc:
                    i, c = pending.pop(0)
                    live[ex.submit(_run_one, target, c, use_judge)] = (i, c.get("id"))

            fill()
            with LOCK:
                RUN["active"] = [cid for _, cid in live.values()]
            while live:
                done, _ = wait(list(live), return_when=FIRST_COMPLETED)
                for fut in done:
                    i, cid = live.pop(fut)
                    rows[i] = fut.result()
                    fill()
                    with LOCK:
                        RUN["done"] = sum(1 for r in rows if r is not None)
                        RUN["rows"] = [r for r in rows if r is not None]
                        RUN["active"] = [c for _, c in live.values()]
                        RUN["elapsed"] = int(time.time() - t0)
        result_rows = [r for r in rows if r is not None]
        summary = grade.summarize(result_rows)
        summary["elapsed"] = round(time.time() - t0, 1)
        with LOCK:
            RUN["summary"] = summary
            RUN["running"] = False
            RUN["active"] = []
            RUN["elapsed"] = int(time.time() - t0)
        # 跑批期间用户可能改了用例，重新读一次最新状态，只写结果，不覆盖用例
        fresh = store.load()
        fresh["last_run"] = {"at": time.strftime("%Y-%m-%d %H:%M:%S"),
                             "summary": summary, "rows": result_rows}
        store.save(fresh)
    except Exception as e:  # noqa: BLE001
        with LOCK:
            RUN["running"] = False
            RUN["active"] = []
            RUN["error"] = "%s: %s" % (type(e).__name__, e)


class Handler(BaseHTTPRequestHandler):
    server_version = "EvalSpec/0.5"

    def log_message(self, fmt, *args):  # 静默，避免刷屏
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False)
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionAbortedError):
            pass

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except json.JSONDecodeError:
            return {}

    # ---------- GET ----------
    def do_GET(self):
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
            return self._send(200, html, "text/html; charset=utf-8")
        if path == "/api/state":
            st = store.load()
            return self._send(200, {"state": st, "llm": llm.status()})
        if path == "/api/settings":
            return self._send(200, {"llm": llm.status()})
        if path == "/api/progress":
            with LOCK:
                return self._send(200, dict(RUN))
        if path == "/api/export":
            st = store.load()
            p = store.export_jsonl(st.get("cases", []))
            data = Path(p).read_text(encoding="utf-8")
            return self._send(200, data, "application/jsonl; charset=utf-8",
                              {"Content-Disposition":
                               'attachment; filename="cases.jsonl"'})
        return self._send(404, {"error": "not found"})

    # ---------- POST ----------
    def do_POST(self):
        path = urlparse(self.path).path
        body = self._body()
        try:
            if path == "/api/config":
                return self._config(body)
            if path == "/api/settings":
                return self._settings(body)
            if path == "/api/generate":
                return self._generate(body)
            if path == "/api/case":
                return self._case(body)
            if path == "/api/run":
                return self._run(body)
            if path == "/api/reset":
                store.save(store._default())
                with LOCK:
                    RUN.update({"running": False, "done": 0, "total": 0, "rows": [],
                                "summary": None, "error": None, "started_at": None,
                                "elapsed": 0, "active": []})
                return self._send(200, {"ok": True})
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            return self._send(500, {"error": "%s: %s" % (type(e).__name__, e)})
        return self._send(404, {"error": "not found"})

    def _settings(self, body):
        llm.save_settings(body)
        st = llm.status()
        if body.get("test") and body.get("api_key"):
            if not st["ok"]:
                return self._send(200, {"ok": False, "llm": st,
                                        "error": "填了密钥但没读到，检查一下是否保存成功"})
            try:
                llm.chat([{"role": "user", "content": "只回复两个字：收到"}], max_tokens=16)
            except Exception as e:  # noqa: BLE001
                return self._send(200, {"ok": False, "llm": st,
                                        "error": "调用失败：%s" % e})
            return self._send(200, {"ok": True, "llm": st})
        return self._send(200, {"ok": True, "llm": st})

    def _config(self, body):
        st = store.load()
        if "requirement" in body:
            st["requirement"] = body["requirement"]
        if "layers" in body:
            st["layers"] = body["layers"] or st["layers"]
        if "target" in body:
            st["target"].update(body["target"])
        if "concurrency" in body:
            try:
                st["concurrency"] = max(1, min(8, int(body["concurrency"])))
            except (TypeError, ValueError):
                pass
        code = body.get("code")
        if code and code.strip():
            p = store.save_code(code)
            st["target"].update({"type": "python", "spec": p})
        store.save(st)
        return self._send(200, {"ok": True, "state": st})

    def _generate(self, body):
        st = store.load()
        n = int(body.get("n") or 8)
        cases, warning = generate.generate(st.get("requirement", ""),
                                           st.get("layers", []),
                                           st.get("target", {}), n=n)
        # 默认追加；replace=1 时清空旧用例重新编号
        existing = [] if body.get("replace") else st.get("cases", [])
        start = len(existing)
        for i, c in enumerate(cases):
            c["id"] = "case-%04d" % (start + i + 1)
        st["cases"] = existing + cases
        st["last_run"] = None
        store.save(st)
        return self._send(200, {"ok": True, "added": len(cases),
                                "warning": warning, "state": st})

    def _case(self, body):
        st = store.load()
        cases = st.get("cases", [])
        cid = body.get("id")
        if body.get("action") == "new":
            cases.append({"id": "case-%04d" % (len(cases) + 1), "kind": st["layers"][0],
                          "title": "新用例", "difficulty": 2,
                          "input": "", "expected": {"key_facts": [], "must_not": [],
                                                    "regex": []},
                          "notes": "", "enabled": True, "source": "manual",
                          "judged": None})
        elif body.get("action") == "delete":
            cases = [c for c in cases if c.get("id") != cid]
        else:
            patch = body.get("patch") or {}
            for c in cases:
                if c.get("id") == cid:
                    allowed = ("kind", "title", "input", "expected", "notes",
                               "difficulty", "enabled")
                    for k in allowed:
                        if k in patch:
                            c[k] = patch[k]
                    break
        st["cases"] = cases
        store.save(st)
        return self._send(200, {"ok": True, "state": st})

    def _run(self, body):
        with LOCK:
            if RUN["running"]:
                return self._send(409, {"error": "已经有一轮在跑"})
            st = store.load()
            cases = [c for c in st.get("cases", []) if c.get("enabled", True)]
            if not cases:
                return self._send(400, {"error": "没有可运行的用例"})
            ttype = (st.get("target") or {}).get("type")
            if ttype in ("ego", "ego-agent") and not runner.ego_bin():
                return self._send(400, {"error": runner.EGO_MISSING})
            try:
                conc = max(1, min(8, int(body.get("concurrency") or st.get("concurrency") or 1)))
            except (TypeError, ValueError):
                conc = 1
            st["concurrency"] = conc
            RUN.update({"running": True, "done": 0, "total": len(cases), "rows": [],
                        "summary": None, "error": None,
                        "started_at": time.strftime("%H:%M:%S"), "elapsed": 0,
                        "concurrency": conc, "active": [c.get("id") for c in cases]})
        t = threading.Thread(target=_run_all,
                             args=(st, bool(body.get("use_judge")), conc), daemon=True)
        t.start()
        return self._send(200, {"ok": True, "total": len(cases), "concurrency": conc})


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    s = llm.status()
    print("=" * 58)
    print("EvalSpec 评测工作台")
    print("  地址   http://%s:%d" % (HOST, PORT))
    print("  模型   %s" % s["note"])
    print("  项目   %s" % store.PROJ)
    print("=" * 58)
    srv = ThreadingHTTPServer((HOST, PORT), Handler)
    url = "http://%s:%d" % (HOST, PORT)
    if os.environ.get("EVALSPEC_NO_BROWSER") != "1":
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")


if __name__ == "__main__":
    main()
