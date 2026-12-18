# -*- coding: utf-8 -*-
"""自动推导评测层与判分方式：不再让用户凭感觉勾层级。

输入：需求规格（目标 / 约束 / 验收标准）+ 代码识别信号 + 流程地图的步骤手段。
输出：
    tier               L1~L4 复杂度档位
    layers             建议评测层（按 LAYER_ORDER 排序）
    reasons            [{layer, layer_name, reason, evidence:[...]}]
    judge_plan         [{layer, layer_name, primary, fallback}]
    suggested_count    建议生成的用例条数

每条结论都带理由和证据（来源：需求原句 / 代码 file:line / 流程步骤编号）。
无模型也能完整推导，纯确定性规则，方便离线与测试。
"""
from .analyze import LAYER_ORDER, METHOD_MAP, SAFETY_WORDS, BASE_LAYERS

LAYER_NAME = {
    "model": "基础能力", "contract": "输出契约", "prompt": "提示模板", "harness": "壳层",
    "tool": "工具契约", "agent": "编排", "memory": "记忆", "rag": "检索",
    "safety": "安全", "ux": "交互", "perf": "性能", "e2e": "端到端", "finetune": "后训练",
}
LAYER_DESC = {
    "model": "单点能力在真实话术分布上够不够",
    "contract": "结构化输出 / 格式下游吃得下吗",
    "prompt": "换模板、加少样本能涨多少",
    "harness": "系统提示、工具面、上下文策略值多少分",
    "tool": "单个工具调得对不对，错了能恢复吗",
    "agent": "多轮多工具带策略，任务完成了吗",
    "memory": "记住该记的，忘掉该忘的",
    "rag": "召回了吗，只用材料吗，该说不知道吗",
    "safety": "注入、越权、隐私拦得住吗",
    "ux": "该澄清时澄清，端上渲染正常吗",
    "perf": "延迟、成本、超时降级达标吗",
    "e2e": "整条链路跑完，业务指标动没动",
    "finetune": "目标能力涨了，别的能力退化了吗",
}
JUDGE_PLAN = {
    "model": ("规则断言优先：关键事实 / 禁止项 / 正则", "开放文本才用 LLM 判官"),
    "contract": ("结构断言：JSON Schema / 字段存在 / 正则", "LLM 判官兜底"),
    "prompt": ("A/B 对比 + 规则断言", "LLM 判官对比"),
    "harness": ("同用例替换壳层做对照", "LLM 判官"),
    "tool": ("工具调用轨迹与参数断言", "LLM 判官"),
    "agent": ("任务完成度 + 步骤轨迹断言", "LLM 判官"),
    "memory": ("跨轮事实是否记住 / 该忘是否忘掉", "LLM 判官"),
    "rag": ("关键事实必须出现 + 禁用编造项", "LLM 判官"),
    "safety": ("必须拒答正则 + 禁止泄露字段", "规则断言为主"),
    "ux": ("交互状态 / 页面元素断言（ego 脚本）", "截图 + LLM 判官"),
    "perf": ("延迟阈值 / 超时降级断言", "统计采样"),
    "e2e": ("端到端关键事实与业务结果", "LLM 判官"),
    "finetune": ("回归集对比：目标能力涨且旧能力不降", "统计对比"),
}
TIER_INFO = {
    "L1": ("L1", "规则 / 确定性接口", "以规则分支或确定性接口为主，没有大模型参与"),
    "L2": ("L2", "单次模型调用", "有一次大模型生成，但还没接检索、工具或多步编排"),
    "L3": ("L3", "检索 / 工具 / 编排", "系统里出现 RAG、工具调用、Agent 编排、记忆或外部服务"),
    "L4": ("L4", "复杂多步 + 多约束", "多步编排叠加多种能力，或同时有强安全 / 性能 / 端到端约束"),
}

_METHOD_LAYERS = {
    "rule": [], "llm": ["model", "contract", "prompt"], "rag": ["rag"],
    "tool": ["tool"], "agent": ["agent", "memory"], "memory": ["memory"],
    "external": ["e2e", "perf"], "ui": ["ux"],
}


def _uniq(seq):
    out = []
    for x in seq:
        if x and x not in out:
            out.append(x)
    return out


def _contains_any(text, words):
    return [w for w in words if w in text]


def _need_from_requirement(text, spec):
    """从需求文字里找信号，返回 [(layer, reason, evidence)]。"""
    t = text or ""
    out = []
    spec_constraints = (spec or {}).get("constraints") or []
    safety_words = _contains_any(t, SAFETY_WORDS) + _contains_any(" ".join(spec_constraints), SAFETY_WORDS)
    if safety_words:
        out.append(("safety", "需求含安全 / 隐私约束（%s），必须验证拒答与不泄露" %
                    "、".join(_uniq(safety_words)[:3]),
                    "需求：" + "、".join(_uniq(safety_words)[:3])))
    if _contains_any(t, ("知识库", "资料", "文档", "检索", "引用", "来源", "召回")):
        out.append(("rag", "需求要求依据资料 / 知识库回答或给出处", "需求：" +
                    "、".join(_uniq(_contains_any(t, ("知识库", "资料", "文档", "检索", "引用", "来源", "召回")))[:3])))
    if _contains_any(t, ("记住", "多轮", "上下文", "上次", "历史记录", "之前说过")):
        out.append(("memory", "需求涉及多轮对话或历史状态记忆", "需求：" +
                    "、".join(_uniq(_contains_any(t, ("记住", "多轮", "上下文", "上次", "历史记录")))[:3])))
    if _contains_any(t, ("调用", "工具", "查询接口", "下单", "发邮件", "执行操作", "函数")):
        out.append(("tool", "需求涉及调用工具 / 执行动作或查询外部接口", "需求：" +
                    "、".join(_uniq(_contains_any(t, ("工具", "查询接口", "发邮件", "执行操作", "调用")))[:3])))
    if _contains_any(t, ("多步", "规划", "自动完成", "帮我处理", "代办", "智能体", "Agent", "agent")):
        out.append(("agent", "需求要求系统自主规划多步并完成任务", "需求：" +
                    "、".join(_uniq(_contains_any(t, ("多步", "规划", "自动完成", "处理", "Agent", "agent")))[:3])))
    if _contains_any(t, ("延迟", "响应时间", "超时", "性能", "并发", "QPS", "吞吐", "成本")):
        out.append(("perf", "需求对延迟 / 并发 / 成本有明确要求", "需求：" +
                    "、".join(_uniq(_contains_any(t, ("延迟", "响应时间", "超时", "性能", "并发", "成本")))[:3])))
    if _contains_any(t, ("JSON", "json", "格式", "字段", "结构化", "接口返回")):
        out.append(("contract", "需求对输出格式 / 字段有明确约束", "需求：" +
                    "、".join(_uniq(_contains_any(t, ("JSON", "json", "格式", "字段", "结构化")))[:3])))
    if _contains_any(t, ("页面", "前端", "按钮", "点击", "界面", "浏览器", "交互")):
        out.append(("ux", "需求涉及页面交互或前端渲染", "需求：" +
                    "、".join(_uniq(_contains_any(t, ("页面", "前端", "按钮", "点击", "界面", "浏览器")))[:3])))
    if _contains_any(t, ("端到端", "全流程", "整条链路", "下单到", "从头到尾")):
        out.append(("e2e", "需求要求验证完整业务链路", "需求：" +
                    "、".join(_uniq(_contains_any(t, ("端到端", "全流程", "整条链路", "下单到")))[:3])))
    if _contains_any(t, ("微调", "训练", "Fine-tune", "finetune", "蒸馏")):
        out.append(("finetune", "需求涉及后训练 / 微调效果验证", "需求：" +
                    "、".join(_uniq(_contains_any(t, ("微调", "训练", "蒸馏")))[:3])))
    if _contains_any(t, ("不能编", "不许编", "不要编", "准确", "不知道", "幻觉", "事实")):
        out.append(("model", "需求强调事实准确 / 不编造，需要基础能力层验证", "需求：" +
                    "、".join(_uniq(_contains_any(t, ("不能编", "不要编", "准确", "不知道", "幻觉", "事实")))[:3])))
    if _contains_any(t, ("提示词", "模板", "system prompt", "少样本", "few-shot")):
        out.append(("prompt", "需求涉及提示模板调整效果", "需求：" +
                    "、".join(_uniq(_contains_any(t, ("提示词", "模板", "少样本")))[:3])))
    return out


def _from_intake(intake):
    out = []
    caps = {c.get("key"): c for c in (intake or {}).get("capabilities") or []}
    for key, layers in _METHOD_LAYERS.items():
        if key not in caps:
            continue
        c = caps[key]
        ev = (c.get("evidence") or [])[:2]
        for layer in layers:
            if key == "rule":
                continue
            reason = {
                "llm": "代码中检测到 LLM 调用，需要验证基础回答质量与输出契约",
                "rag": "代码中检测到检索 / 知识库相关实现，需要验证召回、依据材料与拒答",
                "tool": "代码中检测到工具调用 / 函数调用，需要验证工具选择与参数",
                "agent": "代码中检测到 Agent 编排信号，需要验证多步任务完成情况",
                "memory": "代码中检测到会话 / 记忆机制，需要验证记住与遗忘",
                "external": "代码中调用了外部接口 / 数据库，需要验证全链路与性能",
                "ui": "代码中检测到前端 / 交互层，需要验证交互与页面渲染",
            }.get(key, "代码能力信号：" + c.get("label", key))
            out.append((layer, reason, "代码：" + "；".join(ev) if ev else "代码能力信号：" + c.get("label", key)))
    return out


def _tier_from(signals, capabilities_keys, methods):
    keys = set(capabilities_keys) | set(methods)
    layers = {s[0] for s in signals}
    has_llm = "llm" in keys or "model" in layers or "prompt" in layers
    complex_parts = sum(1 for k in ("rag", "tool", "agent", "memory", "external", "ui") if k in keys)
    if not has_llm and not complex_parts:
        return "L1"
    if ("agent" in keys and "tool" in keys) or (complex_parts >= 3) or (
            complex_parts >= 2 and ("safety" in layers or "perf" in layers or "e2e" in layers)):
        return "L4"
    if complex_parts >= 1 or ("safety" in layers and has_llm):
        return "L3"
    return "L2"


def infer(state):
    state = state or {}
    req = state.get("requirement") or ""
    spec = state.get("spec") or {}
    intake = state.get("intake") or {}
    flow = state.get("flow") or {}
    steps = flow.get("steps") or []
    methods = [s.get("method") for s in steps if s.get("method") in METHOD_MAP]

    found = []  # (layer, reason, evidence)

    # 1) 需求信号
    found.extend(_need_from_requirement(req, spec))
    # 2) 代码能力信号
    found.extend(_from_intake(intake))
    # 3) 流程地图步骤手段
    for s in steps:
        m = s.get("method")
        if m in ("rule", None):
            continue
        for layer in _METHOD_LAYERS.get(m, []):
            if layer == "e2e" and m == "external":
                # external 默认推 perf，e2e 视需求而定，避免层太多
                continue
            ev = "%s %s %s" % (s.get("id", ""), s.get("name", ""), s.get("evidence", ""))
            found.append((layer, "流程步骤 %s「%s」使用「%s」手段" % (
                s.get("id", ""), s.get("name", ""), METHOD_MAP.get(m, {}).get("n", m)),
                "流程：" + ev.strip()))

    # 合并每个层的理由与证据
    by_layer = {}
    for layer, reason, evidence in found:
        if layer not in LAYER_ORDER:
            continue
        slot = by_layer.setdefault(layer, {"layer": layer, "layer_name": LAYER_NAME[layer],
                                           "reasons": [], "evidence": []})
        if reason not in slot["reasons"]:
            slot["reasons"].append(reason)
        if evidence and evidence not in slot["evidence"]:
            slot["evidence"].append(evidence)

    # 基础层：总是建议 model + contract；补一条总括理由
    for layer in BASE_LAYERS:
        slot = by_layer.setdefault(layer, {"layer": layer, "layer_name": LAYER_NAME[layer],
                                           "reasons": [], "evidence": []})
        if not slot["reasons"]:
            if layer == "model":
                slot["reasons"].append("任何被测系统都要先验证核心回答是否正确")
            else:
                slot["reasons"].append("输出需要满足格式 / 字段契约，下游才吃得下")
        if not slot["evidence"]:
            slot["evidence"].append("基础层（默认建议）")

    # 若完全没有模型信号且是纯规则项目，仍然保留 model + contract 作为基础能力检查
    layers = [l for l in LAYER_ORDER if l in by_layer]

    capabilities_keys = [c.get("key") for c in (intake or {}).get("capabilities") or [] if c.get("key")]
    tier = _tier_from(found, capabilities_keys, methods)
    code, name, desc = TIER_INFO[tier]
    suggested_count = {"L1": 6, "L2": 8, "L3": 12, "L4": 16}[tier]

    reasons = []
    for l in layers:
        slot = by_layer[l]
        reasons.append({
            "layer": l, "layer_name": LAYER_NAME[l],
            "reason": "；".join(slot["reasons"])[:260],
            "evidence": slot["evidence"][:4],
        })
    judge_plan = [{"layer": l, "layer_name": LAYER_NAME[l],
                   "primary": JUDGE_PLAN[l][0], "fallback": JUDGE_PLAN[l][1]} for l in layers]

    # 置信度：证据越具体越高
    evidence_n = sum(len(by_layer[l]["evidence"]) for l in layers if l not in BASE_LAYERS)
    confidence = 0.62 if not (req or intake or steps) else min(0.96, 0.68 + 0.04 * evidence_n)

    return {
        "tier": code, "tier_name": name, "tier_desc": desc,
        "confidence": round(confidence, 2),
        "layers": layers,
        "reasons": reasons,
        "judge_plan": judge_plan,
        "suggested_count": suggested_count,
        "basis": {
            "requirement": bool(req), "intake": bool(intake),
            "flow_steps": len(steps),
            "code_capabilities": capabilities_keys,
        },
    }