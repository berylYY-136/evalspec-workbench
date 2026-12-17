# -*- coding: utf-8 -*-
"""被测系统适配器：把一条用例喂给用户的程序，拿回一段文本。

支持四种接法，都在界面上选：
    demo    内置示例程序（demo/target.py），开箱即用
    python  本地 .py 文件，暴露 respond(case) / answer(prompt) / main(case)
    http    POST JSON 到接口，读 {"output": ...} 或纯文本
    cli     跑一条命令，stdin 喂输入，读 stdout
"""
import importlib.util
import json
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _resolve(path):
    p = Path(path)
    if not p.is_absolute():
        p = ROOT / p
    return p


def _load_target(path):
    p = _resolve(path)
    if not p.exists():
        raise FileNotFoundError("找不到目标文件：%s" % p)
    name = "evalspec_target_%d" % (abs(hash(str(p))) % 10 ** 8)
    spec = importlib.util.spec_from_file_location(name, p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    for fn in ("respond", "answer", "main"):
        f = getattr(mod, fn, None)
        if callable(f):
            return f
    raise AttributeError("目标文件里没有 respond / answer / main 函数")


def _call(fn, case):
    try:
        out = fn(case)
    except TypeError:
        out = fn(case.get("input", ""))
    if isinstance(out, (dict, list)):
        return json.dumps(out, ensure_ascii=False)
    return "" if out is None else str(out)


def _run_http(url, case):
    import urllib.request
    body = json.dumps({"input": case.get("input", ""), "case": case}).encode("utf-8")
    req = urllib.request.Request(url, data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as resp:
        raw = resp.read().decode("utf-8", "replace")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return raw
    if isinstance(data, dict):
        for k in ("output", "answer", "text", "result"):
            if k in data:
                v = data[k]
                return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
    return raw


def _run_cli(cmd, case):
    proc = subprocess.run(cmd, shell=True, input=case.get("input", ""),
                          capture_output=True, text=True, timeout=180,
                          encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise RuntimeError("命令退出码 %s：%s" % (proc.returncode, (proc.stderr or "")[:300]))
    return proc.stdout


def run_case(target, case):
    t = (target or {}).get("type", "demo")
    spec = (target or {}).get("spec", "")
    started = time.time()
    try:
        if t == "demo":
            out = _call(_load_target(str(ROOT / "demo" / "target.py")), case)
        elif t == "python":
            out = _call(_load_target(spec or str(ROOT / "workspace" / "target.py")), case)
        elif t == "http":
            if not spec:
                raise ValueError("没有填接口地址")
            out = _run_http(spec, case)
        elif t == "cli":
            if not spec:
                raise ValueError("没有填命令")
            out = _run_cli(spec, case)
        else:
            raise ValueError("未知的接入方式：%s" % t)
        return {"output": out, "error": None, "ms": int((time.time() - started) * 1000)}
    except Exception as e:  # noqa: BLE001
        return {"output": "", "error": "%s: %s" % (type(e).__name__, e),
                "ms": int((time.time() - started) * 1000)}
