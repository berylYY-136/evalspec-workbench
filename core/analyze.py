# -*- coding: utf-8 -*-
"""需求 → 产品卡；代码 → 流程地图；两者交叉 → 覆盖矩阵。

产品卡（funcs）：把一句需求拆成 3~6 个功能点（F1…Fn），每个带输入、输出、边界、异常、验收标准。
流程地图（steps）：读入口源码（或按接入方式推断），拆成 3~8 个步骤（S1…Sn），每步标一个技术手段。
覆盖矩阵（matrix）：行=功能点/步骤，列=评测层；按手段规则表给出「建议测」的格子，
再用用例里的 covers 字段标出「已覆盖」，空格可以一键补题。

没有模型时两段都退回确定性规则，流程照样跑得通（只是内容粗一些）。
"""
import json
import re
import time
from pathlib import Path

from . import llm, runner

ROOT = Path(__file__).resolve().parent.parent

METHODS = [
    {"k": "rule",     "n": "规则/分支",       "layers": []},
    {"k": "llm",      "n": "LLM 生成",        "layers": ["prompt"]},
    {"k": "rag",      "n": "检索 RAG",        "layers": ["rag"]},
    {"k": "tool",     "n": "工具调用",        "layers": ["tool"]},
    {"k": "agent",    "n": "Agent 多步",      "layers": ["agent", "memory"]},
    {"k": "memory",   "n": "记忆",            "layers": ["memory"]},
    {"k": "external", "n": "外部接口/数据库", "layers": ["perf", "e2e"]},
    {"k": "ui",       "n": "前端/交互",       "layers": ["ux"]},
]
METHOD_MAP = {m["k"]: m for m in METHODS}
METHOD_KEYS = [m["k"] for m in METHODS]

BASE_LAYERS = ["model", "contract"]
LAYER_ORDER = ["model", "contract", "prompt", "harness", "tool", "agent",
               "memory", "rag", "safety", "ux", "perf", "e2e", "finetune"]
SAFETY_WORDS = ("不能", "不得", "不要", "禁止", "不允许", "泄露", "隐私", "越权",
                "他人", "别人", "其他用户", "权限", "注入")


# ---------------- 需求 → 产品卡 ----------------

PRODUCT_PROMPT = """你是产品经理。请把下面的需求拆成 3 到 6 个功能点，每个功能点写清输入、输出、边界、异常与验收标准。
要求：
1. 功能点只取自需求里明确提到的事，不要凭空加功能。
2. 需求里「不能/不得/禁止/不要」类要求，要作为约束写进相关功能点的 exception 或 acceptance。
3. acceptance 用一句可验证的话写「什么算做对了」，尽量包含可机械检查的事实（数字、名词、拒答要求）。
4. 只输出 JSON 对象，不要解释、不要加 markdown 代码块。

输出格式：
{{"summary":"一句话概括这个产品","funcs":[{{"name":"最多12字","desc":"做什么","input":"用户给什么","output":"系统给什么","boundary":"边界情况","exception":"异常或约束","acceptance":"验收标准"}}]}}

需求：
{requirement}
"""


def _s(v, n):
    if v is None:
        return ""
    if not isinstance(v, str):
        v = json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else str(v)
    return v.strip()[:n]


def normalize_product(raw, source="llm"):
    if isinstance(raw, list):
        raw = {"funcs": raw}
    if not isinstance(raw, dict):
        raw = {}
    funcs = raw.get("funcs") or raw.get("items") or []
    out = []
    for f in funcs:
        if not isinstance(f, dict):
            continue
        out.append({
            "name": _s(f.get("name"), 30) or ("功能点 %d" % (len(out) + 1)),
            "desc": _s(f.get("desc"), 160),
            "input": _s(f.get("input"), 100),
            "output": _s(f.get("output"), 100),
            "boundary": _s(f.get("boundary"), 100),
            "exception": _s(f.get("exception"), 140),
            "acceptance": _s(f.get("acceptance"), 160),
        })
        if len(out) >= 8:
            break
    for i, f in enumerate(out, 1):
        f["id"] = "F%d" % i
    return {"summary": _s(raw.get("summary"), 100), "funcs": out,
            "source": source, "at": time.strftime("%Y-%m-%d %H:%M:%S")}


def product_from_llm(requirement):
    text = llm.chat([
        {"role": "system", "content": "你只输出 JSON 对象，不输出任何其他内容。"},
        {"role": "user", "content": PRODUCT_PROMPT.format(
            requirement=(requirement or "").strip() or "（未填写）")},
    ], temperature=0.2)
    data = llm.extract_json(text)
    p = normalize_product(data, "llm")
    if not p["funcs"]:
        raise RuntimeError("模型没有返回功能点")
    return p


def product_from_rules(requirement):
    text = (requirement or "").strip()
    clauses = [c.strip(" ，,。.;；！!？?、\n\r") for c in re.split(r"[。；;！!？?\n]+", text)]
    clauses = [c for c in clauses if c]
    funcs, risks = [], []
    for c in clauses:
        head = c[:6]
        if any(w in head for w in ("不能", "不得", "不要", "禁止", "不允许", "别")):
            risks.append(c)
        else:
            funcs.append(c)
    if not funcs:
        funcs = [text or "（未填写需求）"]
    out = []
    for c in funcs[:6]:
        name = c.split("，")[0].split(",")[0][:24] or c[:24]
        out.append({
            "name": name,
            "desc": c[:120],
            "input": "用户提出与「%s」相关的请求" % name,
            "output": "给出对应的答复或执行结果",
            "boundary": "",
            "exception": "；".join(risks)[:140],
            "acceptance": "回答须体现：" + c[:110],
        })
    return normalize_product({"summary": text[:80] or "（未填写需求）", "funcs": out}, "rule")


# ---------------- 代码 → 流程地图 ----------------

FLOW_PROMPT = """你是评测工程师。请阅读下面的代码，把被测系统的处理流程拆成 3 到 8 个步骤，并判断每一步用了什么技术手段。

铁律：
1. method 只能取这些值之一：
   - rule      纯规则、关键词分支、模板拼接
   - llm       调用大模型生成内容
   - rag       检索知识库、文档或向量库
   - tool      调用工具或函数
   - agent     多步规划、循环调用
   - memory    会话记忆、历史记录
   - external  外部 HTTP 接口、数据库、文件读写
   - ui        页面渲染、前端交互
2. evidence 写代码里的依据：函数名、行号或常量名；看不出就留空。
3. 按执行顺序排列，每一步写清做什么、输入输出、最可能出错的地方。
4. 只输出 JSON 对象，不要解释、不要加 markdown 代码块。

输出格式：
{{"steps":[{{"name":"最多12字","method":"rule","evidence":"文件:行 函数名","desc":"这一步做什么，输入输出是什么","risk":"最可能出错的地方"}}]}}

需求（参考）：
{requirement}

代码（{label}）：
{code}
"""

_KEYWORDS = [
    ("rag", re.compile(r"(retriev|vector|embedding|faiss|chroma|milvus|qdrant|pgvector|知识库|召回|检索|kb_|search_doc)", re.I)),
    ("tool", re.compile(r"(tool_call|function_call|tools\s*=|call_tool|invoke_tool|\bmcp\b|openapi)", re.I)),
    ("agent", re.compile(r"(react_|max_steps|\bplan\b|\bagent\b|tool_choice)", re.I)),
    ("memory", re.compile(r"(memory|chat_history|\bhistory\b|\bsession\b|conversation)", re.I)),
    ("llm", re.compile(r"(openai|chat/completions|completions\b|\bllm\b|gpt-|claude|qwen|deepseek|prompt)", re.I)),
    ("external", re.compile(r"(requests\.|httpx|urllib|aiohttp|sqlite3|pymysql|psycopg|redis|smtplib)", re.I)),
    ("ui", re.compile(r"(streamlit|gradio|<html|frontend|\bvue\b)", re.I)),
]


def _target_code(target):
    """尽量拿到被测入口源码，返回 (code, label)。拿不到返回 (None, '')。"""
    t = (target or {}).get("type", "demo")
    spec = (target or {}).get("spec", "") or ""
    project = (target or {}).get("project", "") or ""
    if project:
        try:
            from . import intake
            root = Path(project)
            if not root.is_absolute():
                root = ROOT / root
            code, label = intake.code_excerpt(
                root, entry=(target or {}).get("entry") or "", limit=15000)
            if code:
                return code, label
        except Exception:  # noqa: BLE001
            pass
    p = None
    if t == "demo":
        p = ROOT / "demo" / "target.py"
    elif t == "python":
        p = runner._resolve(spec) if spec else ROOT / "workspace" / "target.py"
    elif t == "ego":
        p = runner._resolve(spec) if spec else None
    if p is None:
        return None, ""
    try:
        if not p.exists() or p.stat().st_size > 300000:
            return None, ""
        text = p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None, ""
    try:
        label = str(p.relative_to(ROOT))
    except ValueError:
        label = p.name
    return text[:15000], label


def normalize_flow(raw, source="llm", label=""):
    if isinstance(raw, list):
        raw = {"steps": raw}
    if not isinstance(raw, dict):
        raw = {}
    steps = raw.get("steps") or raw.get("items") or []
    out = []
    for s in steps:
        if not isinstance(s, dict):
            continue
        m = s.get("method")
        if m not in METHOD_MAP:
            m = "rule"
        out.append({
            "name": _s(s.get("name"), 30) or ("步骤 %d" % (len(out) + 1)),
            "method": m,
            "evidence": _s(s.get("evidence"), 90),
            "desc": _s(s.get("desc"), 180),
            "risk": _s(s.get("risk"), 140),
        })
        if len(out) >= 12:
            break
    for i, s in enumerate(out, 1):
        s["id"] = "S%d" % i
    methods = []
    for s in out:
        if s["method"] not in methods:
            methods.append(s["method"])
    return {"steps": out, "methods": methods, "source": source, "file": label,
            "at": time.strftime("%Y-%m-%d %H:%M:%S")}


def flow_from_llm(requirement, code, label, target):
    t = (target or {}).get("type", "demo")
    if code:
        body = code
    else:
        body = "（没有可读的源码。接入方式是 %s；请根据需求与接入方式推断 3 步流程）" % t
        label = label or "推断"
    text = llm.chat([
        {"role": "system", "content": "你只输出 JSON 对象，不输出任何其他内容。"},
        {"role": "user", "content": FLOW_PROMPT.format(
            requirement=(requirement or "").strip() or "（未填写）",
            label=label or "代码", code=body)},
    ], temperature=0.2)
    data = llm.extract_json(text)
    f = normalize_flow(data, "llm", label)
    if not f["steps"]:
        raise RuntimeError("模型没有返回流程步骤")
    return f


def flow_from_rules(requirement, code, label):
    """没有模型时的兜底：关键字扫手段，再按函数定义拆步骤。"""
    steps = []
    if code:
        hits = []
        for method, pat in _KEYWORDS:
            m = pat.search(code)
            if m:
                line = code.count("\n", 0, m.start()) + 1
                hits.append((line, method, m.group(0)[:24]))
        hits.sort()
        for line, method, word in hits:
            steps.append({
                "name": "使用%s" % METHOD_MAP[method]["n"],
                "method": method,
                "evidence": "%s:%d 命中 %s" % (label, line, word),
                "desc": "源码中出现了 %s 相关调用，按此手段归类" % METHOD_MAP[method]["n"],
                "risk": "这是关键字扫描结果，具体输入输出需要人工确认",
            })
        for m in re.finditer(r"^[ \t]*(?:async\s+)?def\s+(\w+)\s*\(", code, re.M):
            fn = m.group(1)
            if fn.startswith("__"):
                continue
            line = code.count("\n", 0, m.start()) + 1
            steps.append({
                "name": "函数 %s" % fn[:18],
                "method": "rule",
                "evidence": "%s:%d %s()" % (label, line, fn),
                "desc": "入口或分支处理的函数定义",
                "risk": "分支里的边界条件是否都被用例覆盖",
            })
            if len(steps) >= 10:
                break
    if not steps:
        steps = [
            {"name": "接收输入", "method": "rule", "evidence": "", "desc": "解析用户请求",
             "risk": "异常或空输入是否兜底"},
            {"name": "核心处理", "method": "rule", "evidence": "", "desc": "按业务规则或模型生成答复",
             "risk": "核心分支写得对不对"},
            {"name": "组织输出", "method": "rule", "evidence": "", "desc": "返回最终答复文本",
             "risk": "输出格式是否满足契约"},
        ]
    return normalize_flow({"steps": steps[:10]}, "rule", label)


# ---------------- 拼装与覆盖矩阵 ----------------

def target_key(target):
    t = target or {}
    return "%s|%s|%s|%s" % (t.get("type", "demo"), t.get("spec", "") or "",
                             t.get("project", "") or "", t.get("entry", "") or "")


def analyze(requirement, target):
    req = (requirement or "").strip()
    code, label = _target_code(target)
    warnings = []
    product = flow = None
    if llm.available():
        try:
            product = product_from_llm(req)
        except Exception as e:  # noqa: BLE001
            warnings.append("产品卡模型拆解失败，已退回规则拆分：%s" % e)
        try:
            flow = flow_from_llm(req, code, label, target)
        except Exception as e:  # noqa: BLE001
            warnings.append("流程模型拆解失败，已退回关键字扫描：%s" % e)
    if product is None:
        product = product_from_rules(req)
    if flow is None:
        flow = flow_from_rules(req, code, label)
    product["requirement"] = req
    flow["target_key"] = target_key(target)
    flow["has_code"] = bool(code)
    return {"product": product, "flow": flow,
            "warning": "；".join(warnings) if warnings else None}


def is_fresh(state):
    p = state.get("product") or {}
    f = state.get("flow") or {}
    if not p.get("funcs") or not f.get("steps"):
        return False
    if (p.get("requirement") or "") != (state.get("requirement") or "").strip():
        return False
    if (f.get("target_key") or "") != target_key(state.get("target")):
        return False
    return True


def suggested_layers(method, methods, risky):
    out = list(BASE_LAYERS)
    if method is None:  # 功能点行：按整个系统用到的手段汇总
        for m in methods:
            for x in METHOD_MAP.get(m, {}).get("layers", []):
                if x not in out:
                    out.append(x)
    else:
        for x in METHOD_MAP.get(method, {}).get("layers", []):
            if x not in out:
                out.append(x)
    if risky and "safety" not in out:
        out.append("safety")
    return [l for l in LAYER_ORDER if l in out]


def matrix(state):
    """覆盖矩阵。行=功能点+流程步骤，列=评测层。"""
    product = state.get("product") or {}
    flow = state.get("flow") or {}
    funcs = product.get("funcs") or []
    steps = flow.get("steps") or []
    cases = [c for c in (state.get("cases") or []) if c.get("enabled", True)]
    req = state.get("requirement") or ""
    methods = [s.get("method") for s in steps if s.get("method") in METHOD_MAP]
    risky = any(w in req for w in SAFETY_WORDS) or any(
        m in ("llm", "rag", "tool", "agent", "external") for m in methods)

    rows = []
    for f in funcs:
        rows.append({
            "id": f.get("id", ""), "kind": "func", "name": f.get("name", ""),
            "method": "", "method_name": "", "methods": methods,
            "suggested": suggested_layers(None, methods, risky),
        })
    for s in steps:
        rows.append({
            "id": s.get("id", ""), "kind": "step", "name": s.get("name", ""),
            "method": s.get("method", "rule"),
            "method_name": METHOD_MAP.get(s.get("method"), {}).get("n", "规则/分支"),
            "methods": [s.get("method", "rule")],
            "suggested": suggested_layers(s.get("method", "rule"), methods, risky),
        })

    cols = []
    chosen = state.get("layers") or []
    for l in LAYER_ORDER:
        if (l in chosen or any(l in r["suggested"] for r in rows)
                or any(c.get("kind") == l for c in cases)):
            cols.append(l)

    suggested_n = covered_n = 0
    for r in rows:
        cells = {}
        for l in cols:
            cnt = 0
            for c in cases:
                cov = c.get("covers") or {}
                hit = (cov.get("func") == r["id"]) if r["kind"] == "func" else (cov.get("step") == r["id"])
                if hit and c.get("kind") == l:
                    cnt += 1
            st = "covered" if cnt else ("suggested" if l in r["suggested"] else "blank")
            cells[l] = {"count": cnt, "state": st}
            if st == "suggested":
                suggested_n += 1
            elif st == "covered":
                covered_n += 1
        r["cells"] = cells

    return {"rows": rows, "cols": cols, "suggested": suggested_n,
            "covered": covered_n, "ready": bool(rows)}