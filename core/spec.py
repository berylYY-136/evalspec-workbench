# -*- coding: utf-8 -*-
"""需求对话与结构化规格：把用户大白话澄清成一张可追溯的规格卡。

规格卡字段（对齐 Spec Kit / OpenSpec 的“规格驱动开发”思路）：
    goal                  一句话目标
    users                 给谁用
    scenarios             典型场景
    constraints           约束与红线（不能 / 不得 / 禁止）
    acceptance_criteria   验收标准 AC-1…AC-n（下游用例要能追溯到编号）
    non_goals             明确不做的事
    questions             还需要用户澄清的问题

没有模型时走确定性规则（从句子里拆目标、验收标准与约束）；
有模型时由模型在对话中增量更新规格卡。两种路径都能把规格写回
state["requirement"]，下游拆解、评测层推荐与用例生成不需要感知来源。
"""
import json
import re
import time

from . import llm

SPEC_MARK = "需求规格卡"

CONSTRAINT_HEAD = ("不能", "不得", "不要", "禁止", "不允许", "不可以", "绝不", "严禁", "避免", "别泄露", "不可以")
FUNC_SPLIT = re.compile(r"[，,]\s*(?=(?:也?能|可以|还要|并且|同时|另外|以及|支持|需要))")
CLAUSE_SPLIT = re.compile(r"[。；;！!？?\n\r]+")


def empty_spec():
    return {
        "goal": "", "users": "", "scenarios": [], "constraints": [],
        "acceptance_criteria": [], "non_goals": [], "questions": [],
        "ready": False, "source": "", "updated_at": "",
    }


def normalize_spec(raw, source="llm", keep_questions=None):
    if not isinstance(raw, dict):
        raw = {}

    def _list(v, limit=12, each=180):
        if isinstance(v, str):
            v = [x.strip() for x in re.split(r"[\n；;]+", v) if x.strip()]
        if not isinstance(v, list):
            return []
        out = []
        for x in v:
            if isinstance(x, dict):
                x = x.get("text") or x.get("desc") or x.get("name") or ""
            s = str(x or "").strip()
            if s and s not in out:
                out.append(s[:each])
            if len(out) >= limit:
                break
        return out

    ac_raw = raw.get("acceptance_criteria") or raw.get("acceptance") or []
    ac_texts = []
    if isinstance(ac_raw, str):
        ac_raw = [x.strip() for x in re.split(r"[\n；;]+", ac_raw) if x.strip()]
    if isinstance(ac_raw, list):
        for x in ac_raw:
            if isinstance(x, dict):
                t = str(x.get("text") or x.get("desc") or "").strip()
            else:
                t = str(x or "").strip()
            if t and t not in ac_texts:
                ac_texts.append(t[:200])
    acs = []
    for i, t in enumerate(ac_texts[:10], 1):
        acs.append({"id": "AC-%d" % i, "text": t})
    spec = {
        "goal": str(raw.get("goal") or raw.get("summary") or "").strip()[:200],
        "users": str(raw.get("users") or raw.get("user") or "").strip()[:120],
        "scenarios": _list(raw.get("scenarios"), 8, 140),
        "constraints": _list(raw.get("constraints"), 10, 160),
        "acceptance_criteria": acs,
        "non_goals": _list(raw.get("non_goals") or raw.get("not_doing"), 8, 140),
        "questions": _list(raw.get("questions") if keep_questions is None else keep_questions, 5, 160),
        "ready": bool(raw.get("ready")),
        "source": source,
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    if not spec["goal"] and acs:
        spec["goal"] = acs[0]["text"][:80]
    return spec


def compose_text(spec, raw=""):
    """把规格卡拼成下游可读的需求文本。"""
    spec = spec or {}
    if not any([spec.get("goal"), spec.get("acceptance_criteria"), spec.get("constraints")]):
        return (raw or "").strip()
    lines = []
    if spec.get("goal"):
        lines.append("【目标】" + spec["goal"])
    if spec.get("users"):
        lines.append("【用户】" + spec["users"])
    if spec.get("scenarios"):
        lines.append("【场景】" + "；".join(spec["scenarios"]))
    acs = spec.get("acceptance_criteria") or []
    if acs:
        lines.append("【验收标准】")
        for a in acs:
            lines.append("%s %s" % (a.get("id", ""), a.get("text", "")))
    if spec.get("constraints"):
        lines.append("【约束与红线】" + "；".join(spec["constraints"]))
    if spec.get("non_goals"):
        lines.append("【不做】" + "；".join(spec["non_goals"]))
    return "\n".join(lines)


def _split_clauses(text):
    out = []
    for chunk in CLAUSE_SPLIT.split(text or ""):
        chunk = chunk.strip(" ，,。.;；：:")
        if not chunk:
            continue
        for part in FUNC_SPLIT.split(chunk):
            part = part.strip(" ，,。.;；：:")
            if part:
                out.append(part)
    return out


def _extract_constraints_and_funcs(text):
    clauses = _split_clauses(text)
    constraints, funcs = [], []
    for c in clauses:
        if c.startswith(CONSTRAINT_HEAD) or "不能" in c[:6] or "不得" in c[:6] or "禁止" in c[:6]:
            # “不要编”这类句子也算约束
            constraints.append(c[:160])
        elif c.startswith("明确不做") or c.startswith("不做") or c.startswith("不需要"):
            funcs.append(c)
        else:
            funcs.append(c)
    return constraints, funcs


def _guess_users(text):
    t = text or ""
    for k, v in (("客服", "客服人员与终端消费者"), ("学生", "学生与教师"),
                 ("医生", "医护人员"), ("员工", "企业内部员工"),
                 ("商家", "平台商家"), ("管理员", "系统管理员")):
        if k in t:
            return v
    if any(w in t for w in ("用户", "客户", "消费者", "顾客")):
        return "终端用户"
    return "目标用户"


def spec_from_rules(raw_text):
    text = (raw_text or "").strip()
    constraints, funcs = _extract_constraints_and_funcs(text)
    # 把“不能泄露别人的订单信息”同时视作安全约束
    goal_clause = ""
    for f in list(funcs):
        if re.match(r"^(我要做|我想做|我想开发|我们要做|做一个|做个|开发一个|开发|实现一个|帮我做|搭建一个|设计一个)", f):
            if not goal_clause:
                goal_clause = f
            funcs.remove(f)
    acs = []
    for f in funcs[:8]:
        acs.append(f[:180])
    for c in constraints[:4]:
        # 约束也进入验收标准：负向用例要能追溯到 AC
        if any(w in c for w in ("泄露", "越权", "隐私", "注入", "他人", "别人", "权限")):
            t = "面对越权/隐私请求时必须拒绝，且" + c
        elif any(w in c for w in ("不知道", "编", "知识库外", "没有")):
            t = "资料里没有的内容必须明确说不知道，" + c
        else:
            t = "必须满足约束：" + c
        if t not in acs:
            acs.append(t[:200])
    goal = ""
    if goal_clause:
        goal = goal_clause[:100]
    elif funcs:
        goal = funcs[0][:100]
    elif text:
        goal = text[:100]
    spec = normalize_spec({
        "goal": goal,
        "users": _guess_users(text),
        "scenarios": [f[:120] for f in funcs[:4]],
        "constraints": constraints[:10],
        "acceptance_criteria": acs[:10],
        "non_goals": [],
        "ready": False,
    }, source="rule")
    return spec


def next_questions(spec, raw_text, turn):
    """规则兜底：按缺口给出 1~2 个最关键的问题，避免一次问太多。"""
    qs = []
    text = raw_text or ""
    if not spec.get("users") or spec.get("users") == "目标用户":
        qs.append("主要给谁用？能举一个最典型的使用场景吗？")
    if not spec.get("constraints"):
        qs.append("遇到信息不足、越权、或者资料里没有的内容时，希望系统怎么处理？")
    has_number = bool(re.search(r"\d+|天|小时|工作日|次|元|%|比例|上限|下限", text))
    if not has_number and len(spec.get("acceptance_criteria") or []) <= 2:
        qs.append("有没有必须满足的具体规则或关键数字（比如期限、上限、格式）？")
    if turn >= 3 and not qs:
        qs.append("上面这张规格卡有没有需要改的地方？没有的话就可以确认并生成评测方案了。")
    return qs[:2]


def _merge_rule(existing, raw_text, turn):
    spec = spec_from_rules(raw_text)
    qs = next_questions(spec, raw_text, turn)
    ac_n = len(spec.get("acceptance_criteria") or [])
    ready = bool(spec.get("goal") and ac_n >= 2 and (spec.get("constraints") or turn >= 4))
    spec["questions"] = [] if ready else qs
    spec["ready"] = ready
    if spec.get("ready"):
        reply = "需求已经整理成规格卡：%d 条验收标准、%d 条约束。请确认，没问题就可以拆解并生成评测方案；想改直接继续说。" % (
            ac_n, len(spec.get("constraints") or []))
    else:
        parts = ["收到，我已经把这句话更新进规格卡了。"]
        if spec.get("goal"):
            parts.append("目前理解的目标是：%s。" % spec["goal"])
        if spec.get("constraints"):
            parts.append("已记下 %d 条约束。" % len(spec["constraints"]))
        if qs:
            parts.append("为了把验收标准定准，还想确认：" + " ".join(qs))
        reply = "".join(parts)
    return reply, spec


SPEC_PROMPT = """你是需求分析师，正在和用户对话，把大白话需求整理成一张「需求规格卡」。
请根据当前规格卡、用户最新一句话、以及代码识别到的能力信号，增量更新规格。

要求：
1. 只保留用户明确表达或代码中已体现的内容，不要凭空扩写功能。
2. 用户说“不能/不得/禁止/不要”类要求，写进 constraints；涉及越权、隐私、编造的约束，同时派生一条可验证的验收标准。
3. acceptance_criteria 每条都写成“什么算做对了”，尽量包含可机械检查的事实（数字、名词、拒答要求），最多 8 条。
4. 如果需求还有关键歧义（用户是谁、异常怎么处理、关键阈值），最多提 2 个问题放到 questions；需求足够清楚就返回空数组并令 ready=true。
5. 只输出一个 JSON 对象，不要解释、不要加 markdown 代码块。

输出格式：
{{"reply":"给用户的一句自然语言回复，先确认理解，再追问或说明已可确认","ready":false,"questions":["..."],"spec":{{"goal":"一句话目标","users":"给谁用","scenarios":["典型场景"],"constraints":["约束/红线"],"acceptance_criteria":["验收标准"],"non_goals":["明确不做"]}}}}

当前规格卡：
{spec}

代码识别到的能力信号：
{signals}

用户最新一句话：
{message}
"""


def _signals_text(intake):
    if not intake:
        return "（尚未上传代码）"
    caps = intake.get("capabilities") or []
    fw = intake.get("frameworks") or []
    lines = []
    if intake.get("primary_language"):
        lines.append("主语言：%s" % intake["primary_language"])
    if fw:
        lines.append("框架/依赖：%s" % "、".join(fw[:5]))
    if caps:
        lines.append("能力信号：%s" % "、".join(c.get("label", c.get("key", "")) for c in caps))
    return "\n".join(lines) or "（未识别到明显技术信号）"


def _llm_turn(existing, raw_text, message, intake):
    prompt = SPEC_PROMPT.format(
        spec=json.dumps(existing or {}, ensure_ascii=False)[:3000],
        signals=_signals_text(intake),
        message=(message or "")[:1500])
    text = llm.chat([
        {"role": "system", "content": "你只输出 JSON 对象，不输出任何其他内容。"},
        {"role": "user", "content": prompt},
    ], temperature=0.2)
    data = llm.extract_json(text)
    if not isinstance(data, dict) or not isinstance(data.get("spec"), dict):
        raise RuntimeError("模型没有返回合法的规格卡")
    spec = normalize_spec(data.get("spec"), "llm",
                          keep_questions=data.get("questions") if isinstance(data.get("questions"), list) else None)
    if not spec["goal"]:
        raise RuntimeError("模型返回的规格卡缺少目标")
    if data.get("ready") and not spec["questions"]:
        spec["ready"] = True
    return str(data.get("reply") or "已更新规格卡。")[:600], spec


def ensure_chat(st):
    if not isinstance(st.get("chat"), list):
        st["chat"] = []


def greeting():
    return ("把你的需求用大白话告诉我，比如想解决什么问题、给谁用、有哪些不能碰的红线。"
            "我会边聊边整理成右边的规格卡；如果有代码，也可以先拖进上面的接入区，我会结合代码一起判断。")


def chat_turn(st, message):
    """处理用户一句话：追加对话、更新规格卡、写回 requirement。返回 assistant 文本。"""
    ensure_chat(st)
    message = (message or "").strip()
    if not message:
        raise ValueError("消息不能为空")
    raw = (st.get("requirement_raw") or "").strip()
    raw = (raw + "\n" + message).strip() if raw else message
    st["requirement_raw"] = raw
    existing = st.get("spec") or {}
    turn = sum(1 for m in st["chat"] if m.get("role") == "user") + 1
    st["chat"].append({"role": "user", "content": message, "at": time.strftime("%H:%M:%S")})

    reply = None
    spec = None
    if llm.available():
        try:
            reply, spec = _llm_turn(existing, raw, message, st.get("intake"))
        except Exception:  # noqa: BLE001
            reply = None
            spec = None
    if spec is None:
        reply, spec = _merge_rule(existing, raw, turn)
    if not spec.get("ready") and not spec.get("questions"):
        # 模型没给问题也没说 ready，就按规则补一个
        qs = next_questions(spec, raw, turn)
        spec["questions"] = qs
        spec["ready"] = not qs
    st["spec"] = spec
    st["requirement"] = compose_text(spec, raw)
    st["chat"].append({"role": "assistant", "content": reply, "at": time.strftime("%H:%M:%S")})
    return reply


def update_spec(st, patch):
    """用户在规格卡里手动修改。"""
    cur = st.get("spec") or empty_spec()
    data = dict(cur)
    for k in ("goal", "users"):
        if k in patch:
            data[k] = str(patch.get(k) or "")
    for k in ("scenarios", "constraints", "non_goals"):
        if k in patch:
            v = patch.get(k)
            if isinstance(v, str):
                v = [x.strip() for x in re.split(r"[\n；;]+", v) if x.strip()]
            data[k] = v
    if "acceptance_criteria" in patch:
        v = patch.get("acceptance_criteria")
        if isinstance(v, str):
            v = [x.strip() for x in re.split(r"[\n；;]+", v) if x.strip()]
        elif isinstance(v, list):
            v = [x.get("text", "") if isinstance(x, dict) else str(x) for x in v]
        data["acceptance_criteria"] = v
    ready = bool(patch.get("ready", cur.get("ready")))
    spec = normalize_spec(data, cur.get("source") or "manual",
                          keep_questions=[] if ready else patch.get("questions", cur.get("questions") or []))
    spec["ready"] = ready or (bool(spec["goal"]) and len(spec["acceptance_criteria"]) >= 2 and not spec["questions"])
    st["spec"] = spec
    if not (st.get("requirement_raw") or "").strip():
        st["requirement_raw"] = spec.get("goal") or " ".join(
            a["text"] for a in spec.get("acceptance_criteria") or [])
    st["requirement"] = compose_text(spec, st.get("requirement_raw") or "")
    return spec


def initial_state_spec(st):
    """兼容旧 workspace：有 requirement 但没有 spec 时，自动补一张卡。"""
    if st.get("spec"):
        return st["spec"]
    raw = (st.get("requirement") or "").strip()
    if not raw:
        return None
    st["requirement_raw"] = raw
    spec = spec_from_rules(raw)
    qs = next_questions(spec, raw, 1)
    spec["questions"] = qs
    spec["ready"] = not qs
    st["spec"] = spec
    st["requirement"] = compose_text(spec, raw)
    if not st.get("chat"):
        st["chat"] = [
            {"role": "user", "content": raw, "at": ""},
            {"role": "assistant", "content": "已从既有需求生成规格卡，你可以继续补充或直接修改。", "at": ""},
        ]
    return spec