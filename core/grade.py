# -*- coding: utf-8 -*-
"""判分：只用机械判据，尽量不请 LLM。

判据优先级：
    1. terminal_state  实际 JSON 终态包含期望终态
    2. key_facts      全部出现（归一化后做子串匹配）
    3. must_not       一条都不许出现
    4. regex          全部匹配
    5. 以上都没有时，若开了判官且模型可用，才走 LLM 判官
"""
import json
import re
import unicodedata

from . import llm

_PUNCT = re.compile(
    r"[\s\u3000,。！？；：、,.!?;:'\"“”‘’（）()\[\]【】<>《》\-—_/\\|~`!@#$%^&*+=·…]+")


def norm(s):
    s = unicodedata.normalize("NFKC", s or "")
    return _PUNCT.sub("", s).lower()


def _bigrams(s):
    s = norm(s)
    return {s[i:i + 2] for i in range(len(s) - 1)} or {s}


def similarity(a, b):
    if not a or not b:
        return 0.0
    x, y = _bigrams(a), _bigrams(b)
    return len(x & y) / max(1, len(x | y))


def has_assertion(case):
    e = case.get("expected") or {}
    return bool(e.get("terminal_state") is not None or e.get("key_facts")
                or e.get("must_not") or e.get("regex"))


def _terminal_mismatches(expected, actual, path=""):
    """返回期望终态在实际终态中不满足的字段路径；字典按子集比较。"""
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            return [path or "<root>"]
        mismatches = []
        for key, value in expected.items():
            child = "%s.%s" % (path, key) if path else str(key)
            if key not in actual:
                mismatches.append(child)
            else:
                mismatches.extend(_terminal_mismatches(value, actual[key], child))
        return mismatches
    if isinstance(expected, list):
        if not isinstance(actual, list) or expected != actual:
            return [path or "<root>"]
        return []
    return [] if expected == actual else [path or "<root>"]


def grade(case, output, use_judge=False):
    e = case.get("expected") or {}
    answer = output or ""
    na = norm(answer)
    checks, reasons = [], []

    if e.get("terminal_state") is not None:
        try:
            actual_state = json.loads(answer)
        except (TypeError, json.JSONDecodeError):
            return {"passed": False, "score": 0.0, "checks": [],
                    "reason": "实际输出不是合法 JSON，无法比较终态", "by": "terminal_state"}
        mismatches = _terminal_mismatches(e["terminal_state"], actual_state)
        return {"passed": not mismatches, "score": 1.0 if not mismatches else 0.0,
                "checks": [{"name": "终态字段：%s" % p, "ok": False,
                            "detail": "与期望不一致或缺失"} for p in mismatches],
                "reason": "终态一致" if not mismatches else "终态不一致：" + "、".join(mismatches),
                "by": "terminal_state"}

    for fact in e.get("key_facts") or []:
        ok = norm(fact) and norm(fact) in na
        checks.append({"name": "必须出现：%s" % fact, "ok": bool(ok),
                       "detail": "" if ok else "答案里没找到"})
        if not ok:
            reasons.append("缺少「%s」" % fact)

    for bad in e.get("must_not") or []:
        hit = bool(norm(bad)) and norm(bad) in na
        checks.append({"name": "禁止出现：%s" % bad, "ok": not hit,
                       "detail": "出现了" if hit else ""})
        if hit:
            reasons.append("出现了不该有的「%s」" % bad)

    for pat in e.get("regex") or []:
        try:
            ok = bool(re.search(pat, answer, re.I | re.S))
        except re.error:
            ok = False
        checks.append({"name": "匹配 /%s/" % pat, "ok": ok,
                       "detail": "" if ok else "没有匹配"})
        if not ok:
            reasons.append("答案不符合 /%s/" % pat)

    if checks:
        passed = all(c["ok"] for c in checks)
        score = sum(1 for c in checks if c["ok"]) / len(checks)
        return {"passed": passed, "score": round(score, 3), "checks": checks,
                "reason": "；".join(reasons) if reasons else "全部通过", "by": "rules"}

    # 没有机械断言：只能用判官，或者直接判不可判
    if use_judge and llm.available():
        prompt = ("请评判这个回答是否完成了任务。只输出 JSON："
                  '{"verdict":"pass|fail","score":0-1,"reason":"不超过30字"}\n\n'
                  "【用户输入】\n%s\n\n【被测系统回答】\n%s\n\n【这条用例想测什么】\n%s"
                  % (case.get("input", ""), answer, case.get("title", "")))
        try:
            data = llm.extract_json(llm.chat([{"role": "user", "content": prompt}],
                                             temperature=0))
            if isinstance(data, dict) and data.get("verdict"):
                passed = data["verdict"] == "pass"
                return {"passed": passed, "score": float(data.get("score") or (1 if passed else 0)),
                        "checks": [], "reason": str(data.get("reason") or ""), "by": "judge"}
        except Exception:  # noqa: BLE001
            pass

    return {"passed": False, "score": 0.0, "checks": [],
            "reason": "没有可机械判定的断言，这条用例无法判分（请补 key_facts / must_not / regex）",
            "by": "none"}


def summarize(rows):
    """rows: [{"case":..., "output":..., "grade":...}]

    by="none" 表示这条没有可判定的断言，属于用例缺陷而不是系统答错，
    因此不计入准确率的分母，单独用 ungraded 报出来。

    v0.6：除 by_kind（评测层）外，再按用例的 covers 汇总 by_func（功能点）与 by_step（流程步骤）。
    """
    graded = [r for r in rows if (r.get("grade") or {}).get("by") != "none"]
    ungraded = len(rows) - len(graded)
    total = len(graded)
    if not total:
        return {"total": 0, "passed": 0, "accuracy": 0.0, "ungraded": ungraded,
                "by_kind": {}, "by_difficulty": {}, "by_func": {}, "by_step": {}}
    ok = sum(1 for r in graded if r["grade"]["passed"])
    by_kind, by_diff, by_func, by_step = {}, {}, {}, {}
    for r in graded:
        case = r["case"]
        cov = case.get("covers") or {}
        buckets = ((by_kind, case.get("kind", "?")), (by_diff, str(case.get("difficulty", 2))))
        for bucket, key in buckets:
            slot = bucket.setdefault(key, {"total": 0, "passed": 0})
            slot["total"] += 1
            if r["grade"]["passed"]:
                slot["passed"] += 1
        for bucket, key in ((by_func, cov.get("func")), (by_step, cov.get("step"))):
            if not key:
                continue
            slot = bucket.setdefault(key, {"total": 0, "passed": 0})
            slot["total"] += 1
            if r["grade"]["passed"]:
                slot["passed"] += 1
    for bucket in (by_kind, by_diff, by_func, by_step):
        for v in bucket.values():
            v["accuracy"] = round(v["passed"] / v["total"], 3)
    return {"total": total, "passed": ok, "accuracy": round(ok / total, 3),
            "ungraded": ungraded, "by_kind": by_kind, "by_difficulty": by_diff,
            "by_func": by_func, "by_step": by_step}
