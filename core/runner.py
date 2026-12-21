# -*- coding: utf-8 -*-
"""被测系统适配器：把一条用例喂给被测对象，拿回一段文本。

支持六种接法，都在界面上选：
    demo       内置示例程序（demo/target.py），开箱即用
    python     本地 .py 文件，暴露 respond(case) / answer(prompt) / main(case)
    http       POST JSON 到接口，读 {"output": ...} 或纯文本
    cli        跑一条命令，stdin 喂输入，读 stdout
    ego        在 ego(lite) 浏览器里跑一个 .mjs 脚本，每条用例独占一个 Space
    ego-agent  跑一条 Agent 命令，每条用例独立进程、独立 Space，stdout 当答案

ego(lite) 的 ego-browser 把浏览器能力包成页面 API（taskSpace / page.goto /
page.snapshot / page.fill / page.click ...），一个 Space 就是一个独立任务空间，
不同 Space 可以同时跑。所以这里每条用例自动开一个独立 Space，配合并发跑批。
"""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EGO_MARK = "__EVALSPEC_RESULT__"
PYTHON_MARK = "__EVALSPEC_PYTHON_RESULT__"
EGO_MISSING = ("没有找到 ego-browser 命令。请先安装 ego(lite) 并完成引导，"
               "它会把 ego-browser 加到 PATH；装好后重启一下启动脚本。")


def _resolve(path):
    p = Path(path)
    if not p.is_absolute():
        p = ROOT / p
    return p


def _timeout(name, default):
    try:
        v = float(os.environ.get(name, ""))
        return v if v > 0 else default
    except ValueError:
        return default


def ego_bin():
    """返回 ego-browser 可执行文件路径；找不到返回 None。"""
    cand = os.environ.get("EVALSPEC_EGO_BIN")
    if cand:
        return cand if (shutil.which(cand) or Path(cand).exists()) else None
    return shutil.which("ego-browser")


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


def _target_env():
    """复制普通运行环境，但不把工作台与常见服务密钥交给被测代码。"""
    blocked = ("KEY", "TOKEN", "SECRET", "PASSWORD", "CREDENTIAL")
    env = {}
    for name, value in os.environ.items():
        upper = name.upper()
        if upper.startswith(("EVALSPEC_", "OPENAI_")) or any(word in upper for word in blocked):
            continue
        env[name] = value
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _run_python(path, case):
    """在独立 Python 进程中调用用户目标；这是进程隔离，不是安全沙箱。"""
    p = _resolve(path)
    if not p.exists():
        raise FileNotFoundError("找不到目标文件：%s" % p)
    child = r'''
import importlib.util
import json
import sys
import traceback
from pathlib import Path

path = Path(sys.argv[1]).resolve()
case = json.loads(sys.stdin.read())
sys.path.insert(0, str(path.parent))
payload = {"ok": False, "output": "", "error": ""}
try:
    spec = importlib.util.spec_from_file_location("evalspec_target", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    fn = next((getattr(mod, name, None) for name in ("respond", "answer", "main")
               if callable(getattr(mod, name, None))), None)
    if fn is None:
        raise AttributeError("目标文件里没有 respond / answer / main 函数")
    try:
        out = fn(case)
    except TypeError:
        out = fn(case.get("input", ""))
    if isinstance(out, (dict, list)):
        out = json.dumps(out, ensure_ascii=False)
    payload.update({"ok": True, "output": "" if out is None else str(out)})
except Exception:
    payload["error"] = traceback.format_exc(limit=8)
print(sys.argv[2] + json.dumps(payload, ensure_ascii=False))
'''
    timeout = _timeout("EVALSPEC_PYTHON_TIMEOUT", 120)
    try:
        proc = subprocess.run(
            [sys.executable, "-I", "-X", "utf8", "-c", child, str(p), PYTHON_MARK],
            input=json.dumps(case, ensure_ascii=False), capture_output=True,
            text=True, timeout=timeout, encoding="utf-8", errors="replace",
            env=_target_env(), cwd=str(p.parent), shell=False,
        )
    except subprocess.TimeoutExpired as e:
        raise RuntimeError("Python 目标执行超时（%.1f 秒）" % timeout) from e
    payload = None
    for line in reversed((proc.stdout or "").splitlines()):
        if line.startswith(PYTHON_MARK):
            try:
                payload = json.loads(line[len(PYTHON_MARK):])
            except json.JSONDecodeError:
                payload = None
            break
    if payload is None:
        detail = ((proc.stderr or proc.stdout or "").strip())[-500:]
        raise RuntimeError("Python 目标没有返回有效结果（退出码 %s）：%s"
                           % (proc.returncode, detail))
    if not payload.get("ok"):
        raise RuntimeError("Python 目标报错：%s" % str(payload.get("error") or "")[-1000:])
    return payload.get("output", "")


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


# ---------------- ego(lite) ----------------

def _space_name(case):
    """每条用例一个只含字母数字和连字符的 Space 名，并发时互不干扰。"""
    cid = str(case.get("id") or "case")
    safe = "".join(ch if (ch.isalnum() or ch == "-") else "-" for ch in cid).lower()
    return "evalspec-%s-%s" % (safe, os.urandom(3).hex())


def _ego_wrapper(user_code, case, space):
    """把用户的脚本裹进工作台的壳：建 Space、注入 page/task/input、回传结果、收尾。"""
    case_json = json.dumps(case, ensure_ascii=False)
    input_json = json.dumps(case.get("input", ""), ensure_ascii=False)
    space_json = json.dumps(space)
    mark_json = json.dumps(EGO_MARK)
    return (
        "const __case = %s;\n"
        "const __input = %s;\n"
        "const task = await taskSpace(%s);\n"
        "const page = task.page(\"p1\");\n"
        "const input = __input;\n"
        "const caseData = __case;\n"
        "let __payload = { ok: false, output: \"\", error: \"\" };\n"
        "try {\n"
        "  const __r = await (async () => {\n"
        "%s\n"
        "  })();\n"
        "  __payload.ok = true;\n"
        "  __payload.output = (typeof __r === \"string\") ? __r : (__r == null ? \"\" : JSON.stringify(__r));\n"
        "} catch (e) {\n"
        "  __payload.error = String((e && e.stack) || e);\n"
        "} finally {\n"
        "  console.log(%s + JSON.stringify(__payload));\n"
        "  try { await task.finish({ keep: [] }); } catch (e) {}\n"
        "}\n"
    ) % (case_json, input_json, space_json, user_code, mark_json)


def _run_ego_script(spec, case):
    if not spec:
        raise ValueError("没有填 ego 脚本路径")
    p = _resolve(spec)
    if not p.exists():
        raise FileNotFoundError("找不到 ego 脚本：%s" % p)
    exe = ego_bin()
    if not exe:
        raise RuntimeError(EGO_MISSING)
    code = _ego_wrapper(p.read_text(encoding="utf-8"), case, _space_name(case))
    proc = subprocess.run('"%s" nodejs' % exe, shell=True, input=code,
                          capture_output=True, text=True,
                          timeout=_timeout("EVALSPEC_EGO_TIMEOUT", 300),
                          encoding="utf-8", errors="replace")
    out = proc.stdout or ""
    data = None
    for line in reversed(out.splitlines()):
        if line.startswith(EGO_MARK):
            try:
                data = json.loads(line[len(EGO_MARK):])
            except json.JSONDecodeError:
                data = None
            break
    if data is None:
        detail = ((proc.stderr or out or "").strip())[-300:]
        raise RuntimeError("ego-browser 没有返回结果（退出码 %s）：%s"
                           % (proc.returncode, detail))
    if not data.get("ok"):
        raise RuntimeError("ego 脚本报错：%s" % str(data.get("error") or "")[:400])
    return data.get("output", "")


def _run_ego_agent(cmd, case):
    if not cmd:
        raise ValueError("没有填 Agent 命令")
    exe = ego_bin()
    if not exe:
        raise RuntimeError(EGO_MISSING)
    env = os.environ.copy()
    env.update({
        "EVALSPEC_SPACE": _space_name(case),
        "EVALSPEC_CASE_ID": str(case.get("id", "")),
        "EVALSPEC_INPUT": case.get("input", ""),
        "EVALSPEC_CASE": json.dumps(case, ensure_ascii=False),
        "EVALSPEC_EGO_BROWSER": exe,
    })
    proc = subprocess.run(cmd, shell=True, input=case.get("input", ""),
                          capture_output=True, text=True, env=env,
                          timeout=_timeout("EVALSPEC_AGENT_TIMEOUT", 600),
                          encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise RuntimeError("Agent 命令退出码 %s：%s"
                           % (proc.returncode, (proc.stderr or "")[:300]))
    return proc.stdout


def run_case(target, case):
    t = (target or {}).get("type", "demo")
    spec = (target or {}).get("spec", "")
    started = time.time()
    try:
        if t == "demo":
            out = _call(_load_target(str(ROOT / "demo" / "target.py")), case)
        elif t == "python":
            out = _run_python(spec or str(ROOT / "workspace" / "target.py"), case)
        elif t == "http":
            if not spec:
                raise ValueError("没有填接口地址")
            out = _run_http(spec, case)
        elif t == "cli":
            if not spec:
                raise ValueError("没有填命令")
            out = _run_cli(spec, case)
        elif t == "ego":
            out = _run_ego_script(spec, case)
        elif t == "ego-agent":
            out = _run_ego_agent(spec, case)
        else:
            raise ValueError("未知的接入方式：%s" % t)
        return {"output": out, "error": None, "ms": int((time.time() - started) * 1000)}
    except Exception as e:  # noqa: BLE001
        return {"output": "", "error": "%s: %s" % (type(e).__name__, e),
                "ms": int((time.time() - started) * 1000)}
