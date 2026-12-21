# -*- coding: utf-8 -*-
"""项目状态：一个 JSON 文件，落在 workspace/ 下，随时可备份、可进版本库。"""
import json
import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_work_env = os.environ.get("EVALSPEC_WORKSPACE")
WORK = Path(_work_env) if _work_env else ROOT / "workspace"
PROJ = WORK / "project.json"
_LOCK = threading.RLock()

DEFAULT_LAYERS = ["model", "contract", "agent", "rag", "safety"]


def _default():
    return {
        "requirement": "",
        "requirement_raw": "",
        "spec": None,
        "chat": [],
        "layers_mode": "auto",
        "layers": DEFAULT_LAYERS,
        "recommendation": None,
        "intake": None,
        "target": {"type": "demo", "spec": "", "code": "", "project": "", "entry": ""},
        "concurrency": 1,
        "product": None,
        "flow": None,
        "cases": [],
        "last_run": None,
        "updated_at": "",
    }


def load():
    with _LOCK:
        WORK.mkdir(exist_ok=True)
        if not PROJ.exists():
            return _default()
        try:
            state = json.loads(PROJ.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return _default()
        base = _default()
        base.update(state or {})
        # 兼容旧 workspace：target 补新版字段
        tgt = dict(base.get("target") or {})
        for k in ("type", "spec", "code", "project", "entry"):
            tgt.setdefault(k, "demo" if k == "type" else "")
        base["target"] = tgt
        if base.get("layers_mode") not in ("auto", "manual"):
            base["layers_mode"] = "auto"
        if not isinstance(base.get("chat"), list):
            base["chat"] = []
        cases = base.get("cases")
        if not isinstance(cases, list):
            cases = []
        for case in cases:
            if isinstance(case, dict):
                case.setdefault("status", "draft")
                case.setdefault("split", "dev")
        base["cases"] = cases
        return base


def save(state):
    with _LOCK:
        WORK.mkdir(exist_ok=True)
        state["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        tmp = PROJ.with_suffix(PROJ.suffix + ".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            os.replace(tmp, PROJ)
        finally:
            if tmp.exists():
                tmp.unlink()
        return state


def update(mutator):
    """在同一把锁内完成读取、修改与保存，返回保存后的项目状态。"""
    with _LOCK:
        state = load()
        mutator(state)
        return save(state)


@contextmanager
def transaction():
    """把一组读取与写入操作作为单个进程内事务执行。"""
    with _LOCK:
        yield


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
