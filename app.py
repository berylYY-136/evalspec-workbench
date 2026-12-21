# -*- coding: utf-8 -*-
"""EvalSpec 本地应用：python app.py → 浏览器打开 http://127.0.0.1:8766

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
from core import analyze, llm, recommend, spec, intake  # noqa: E402

HOST = os.environ.get("EVALSPEC_HOST", "127.0.0.1")
PORT = int(os.environ.get("EVALSPEC_PORT", "8766"))

RUN = {"running": False, "done": 0, "total": 0, "rows": [], "summary": None,
       "error": None, "started_at": None, "elapsed": 0,
       "concurrency": 1, "active": []}
LOCK = threading.Lock()


def _finalize(st):
    """自动推导评测层并写回 state（auto 模式下覆盖 layers，manual 模式保留用户选择）。"""
    try:
        spec.initial_state_spec(st)
    except Exception:  # noqa: BLE001
        pass
    rec = recommend.infer(st)
    st["recommendation"] = rec
    if st.get("layers_mode", "auto") != "manual":
        st["layers_mode"] = "auto"
        st["layers"] = list(rec["layers"])
    return rec


def _payload(st):
    """接口统一返回体：状态 + 模型状态 + 覆盖矩阵 + 拆解是否保鲜。"""
    rec = _finalize(st)
    return {"state": st, "llm": llm.status(), "intake": st.get("intake"),
            "spec": st.get("spec"), "chat": st.get("chat", []),
            "recommendation": rec,
            "matrix": analyze.matrix(st), "fresh": analyze.is_fresh(st)}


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
        def commit_result(fresh):
            fresh["last_run"] = {"at": time.strftime("%Y-%m-%d %H:%M:%S"),
                                 "summary": summary, "rows": result_rows}
        store.update(commit_result)
    except Exception as e:  # noqa: BLE001
        with LOCK:
            RUN["running"] = False
            RUN["active"] = []
            RUN["error"] = "%s: %s" % (type(e).__name__, e)


class Handler(BaseHTTPRequestHandler):
    server_version = "EvalSpec/0.9"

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
            return self._send(200, _payload(store.load()))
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
        with store.transaction():
            path = urlparse(self.path).path
            body = self._body()
            try:
                if path == "/api/config":
                    return self._config(body)
                if path == "/api/settings":
                    return self._settings(body)
                if path == "/api/upload":
                    return self._upload(body)
                if path == "/api/intake/apply":
                    return self._intake_apply(body)
                if path == "/api/spec/chat":
                    return self._spec_chat(body)
                if path == "/api/spec":
                    return self._spec_update(body)
                if path == "/api/analyze":
                    return self._analyze(body)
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
                    out = _payload(store.load())
                    out["ok"] = True
                    return self._send(200, out)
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
        if "requirement" in body and "spec" not in body:
            st["requirement"] = body["requirement"]
            st["requirement_raw"] = body["requirement"]
            st["spec"] = None
            st["chat"] = []
        if "layers_mode" in body and body["layers_mode"] in ("auto", "manual"):
            st["layers_mode"] = body["layers_mode"]
        if "layers" in body:
            st["layers"] = body["layers"] or st["layers"]
            if "layers_mode" not in body:
                st["layers_mode"] = "manual"
        if body.get("clear_intake"):
            st["intake"] = None
            st["target"].update({"type": "demo", "spec": "", "project": "", "entry": ""})
            st["product"] = None
            st["flow"] = None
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
            st["target"].update({"type": "python", "spec": p, "project": "", "entry": ""})
        _finalize(st)
        store.save(st)
        out = _payload(st)
        out["ok"] = True
        return self._send(200, out)

    def _upload(self, body):
        try:
            info = intake.save_upload(files=body.get("files"),
                                      zip_name=body.get("zip_name"),
                                      zip_b64=body.get("zip_b64"))
        except ValueError as e:
            return self._send(400, {"error": str(e)})
        st = store.load()
        st["intake"] = info
        ad = info.get("adapter") or {}
        if ad.get("type") == "python" and info.get("entry"):
            st["target"].update({
                "type": "python",
                "spec": "%s/%s" % (info["project_dir"], info["entry"]),
                "project": info["project_dir"],
                "entry": info["entry"],
            })
        else:
            st["target"]["project"] = info["project_dir"]
            st["target"]["entry"] = info.get("entry") or ""
        st["product"] = None
        st["flow"] = None
        st["last_run"] = None
        _finalize(st)
        store.save(st)
        out = _payload(st)
        out.update({"ok": True, "intake": info, "added": info.get("file_count", 0)})
        return self._send(200, out)

    def _intake_apply(self, body):
        st = store.load()
        info = st.get("intake") or {}
        if body.get("use_demo") or not info:
            st["intake"] = None
            st["target"].update({"type": "demo", "spec": "", "project": "", "entry": ""})
            st["product"] = None
            st["flow"] = None
            st["last_run"] = None
            _finalize(st)
            store.save(st)
            out = _payload(st)
            out["ok"] = True
            return self._send(200, out)
        entry = str(body.get("entry") or "").strip()
        fn = str(body.get("function") or "").strip()
        cands = info.get("entry_candidates") or []
        cand = next((e for e in cands if e.get("path") == entry and (not fn or e.get("function") == fn)), None)
        if cand is None:
            cand = next((e for e in cands if e.get("path") == entry), None)
        if not entry or not cand:
            return self._send(400, {"error": "这个入口候选不存在"})
        if cand.get("language") != "Python":
            return self._send(400, {"error": "当前运行器只能自动调用 Python 入口，其他语言请在高级设置里用 HTTP / 命令行接入"})
        st["target"].update({
            "type": "python",
            "spec": "%s/%s" % (info["project_dir"], entry),
            "project": info["project_dir"],
            "entry": entry,
        })
        info["entry"] = entry
        info["entry_function"] = cand.get("function") or ""
        info["adapter"] = {
            "type": "python", "spec": "%s/%s" % (info["project_dir"], entry),
            "confidence": cand.get("score", 0.9),
            "label": "本地 Python 文件 · %s()" % (cand.get("function") or "respond"),
            "needs_confirm": False,
            "reason": "手动选用 %s 的 %s(...) 作为入口。" % (entry, cand.get("function") or "respond"),
        }
        info["entry_function"] = cand.get("function") or ""
        st["intake"] = info
        st["product"] = None
        st["flow"] = None
        st["last_run"] = None
        _finalize(st)
        store.save(st)
        out = _payload(st)
        out["ok"] = True
        return self._send(200, out)

    def _spec_chat(self, body):
        st = store.load()
        try:
            reply = spec.chat_turn(st, body.get("message") or "")
        except ValueError as e:
            return self._send(400, {"error": str(e)})
        _finalize(st)
        store.save(st)
        out = _payload(st)
        out.update({"ok": True, "reply": reply})
        return self._send(200, out)

    def _spec_update(self, body):
        st = store.load()
        patch = body.get("spec") if isinstance(body.get("spec"), dict) else body
        spec.update_spec(st, patch or {})
        _finalize(st)
        store.save(st)
        out = _payload(st)
        out.update({"ok": True})
        return self._send(200, out)

    def _analyze(self, body):
        st = store.load()
        if "requirement" in body and "spec" not in body:
            st["requirement"] = body["requirement"]
            st["requirement_raw"] = body["requirement"]
            st["spec"] = None
        if "target" in body:
            st["target"].update(body["target"])
        _finalize(st)
        if not (st.get("requirement") or "").strip():
            return self._send(400, {"error": "先写需求（可以直接在对话里说）"})
        res = analyze.analyze(st.get("requirement", ""), st.get("target") or {})
        st["product"] = res["product"]
        st["flow"] = res["flow"]
        rec = _finalize(st)
        store.save(st)
        out = _payload(st)
        out.update({"ok": True, "warning": res["warning"],
                    "note": "已拆出 %d 个功能点、%d 个流程步骤，自动判定为 %s · %s"
                            % (len(res["product"]["funcs"]), len(res["flow"]["steps"]),
                               rec["tier"], rec["tier_name"])})
        return self._send(200, out)

    def _generate(self, body):
        st = store.load()
        _finalize(st)
        n = int(body.get("n") or 8)
        focus = body.get("focus") if isinstance(body.get("focus"), dict) else None
        if focus is not None:
            focus = {"func": str(focus.get("func") or ""), "step": str(focus.get("step") or ""),
                     "kind": str(focus.get("kind") or "")}
            if focus["kind"] not in analyze.LAYER_ORDER:
                focus = None
            elif focus["kind"] not in st.get("layers", []):
                st["layers_mode"] = "manual"
                st["layers"] = list(st.get("layers", [])) + [focus["kind"]]
        note = ""
        if not analyze.is_fresh(st):
            res = analyze.analyze(st.get("requirement", ""), st.get("target") or {})
            st["product"] = res["product"]
            st["flow"] = res["flow"]
            _finalize(st)
            note = ("生成前先拆解了需求与代码：%d 个功能点、%d 个流程步骤"
                    % (len(res["product"]["funcs"]), len(res["flow"]["steps"])))
            if res.get("warning"):
                note += "（%s）" % res["warning"]
        cases, warning = generate.generate(st.get("requirement", ""), st.get("layers", []),
                                           st.get("target") or {}, n=n,
                                           product=st.get("product"), flow=st.get("flow"),
                                           focus=focus)
        replace = bool(body.get("replace")) and not focus
        existing = [] if replace else st.get("cases", [])
        start = len(existing)
        for i, c in enumerate(cases):
            c["id"] = "case-%04d" % (start + i + 1)
        st["cases"] = existing + cases
        st["last_run"] = None
        store.save(st)
        out = _payload(st)
        out.update({"ok": True, "added": len(cases), "warning": warning, "note": note})
        return self._send(200, out)

    def _case(self, body):
        st = store.load()
        cases = st.get("cases", [])
        cid = body.get("id")
        if body.get("action") == "new":
            cases.append({"id": "case-%04d" % (len(cases) + 1), "kind": st["layers"][0],
                          "title": "新用例", "difficulty": 2,
                          "status": "draft", "split": "dev",
                          "input": "", "expected": {"key_facts": [], "must_not": [],
                                                    "regex": []},
                          "covers": {"func": "", "step": ""},
                          "notes": "", "enabled": True, "source": "manual",
                          "judged": None})
        elif body.get("action") == "delete":
            cases = [c for c in cases if c.get("id") != cid]
        else:
            patch = body.get("patch") or {}
            for c in cases:
                if c.get("id") == cid:
                    allowed = ("kind", "status", "split", "title", "input", "expected",
                               "notes", "difficulty", "enabled")
                    for k in allowed:
                        if k in patch:
                            c[k] = patch[k]
                    if "covers" in patch and isinstance(patch["covers"], dict):
                        c["covers"] = {"func": str(patch["covers"].get("func") or ""),
                                       "step": str(patch["covers"].get("step") or "")}
                    break
        st["cases"] = cases
        store.save(st)
        out = _payload(st)
        out["ok"] = True
        return self._send(200, out)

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
