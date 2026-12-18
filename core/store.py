# -*- coding: utf-8 -*-
"""项目状态：一个 JSON 文件，落在 workspace/ 下，随时可备份、可进版本库。"""
import json
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORK = ROOT / "workspace"
PROJ = WORK / "project.json"

DEFAULT_LAYERS = ["model", "contract", "agent", "rag", "safety"]


def _default():
    return {
        "requirement": "",
        "layers": DEFAULT_LAYERS,
        "target": {"type": "demo", "spec": "", "code": ""},
        "concurrency": 1,
        "product": None,
        "flow": None,
        "cases": [],
        "last_run": None,
        "updated_at": "",
    }


def load():
    WORK.mkdir(exist_ok=True)
    if not PROJ.exists():
        return _default()
    try:
        state = json.loads(PROJ.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return _default()
    base = _default()
    base.update(state or {})
    return base


def save(state):
    WORK.mkdir(exist_ok=True)
    state["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    PROJ.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    return state


def save_code(code):
    """把用户粘的代码落成文件，返回绝对路径。"""
    WORK.mkdir(exist_ok=True)
    p = WORK / "target.py"
    p.write_text(code, encoding="utf-8")
    return str(p)


def export_jsonl(cases):
    WORK.mkdir(exist_ok=True)
    p = WORK / "cases.jsonl"
    with open(p, "w", encoding="utf-8", newline="\n") as fh:
        for c in cases:
            fh.write(json.dumps(c, ensure_ascii=False) + "\n")
    return str(p)
