# -*- coding: utf-8 -*-
"""代码接入与自动识别：拖入文件夹 / zip 后，自动判别语言、框架、入口与能力信号。

设计目标：用户不需要先选“Python 文件 / HTTP / 命令行”。把代码丢进来，
系统扫描后给出一张“识别结果卡”，可执行的 Python 入口会自动接上；
识别不准时再在高级设置里改。
"""
import base64
import binascii
import io
import json
import re
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROJECTS = ROOT / "workspace" / "projects"

IGNORE_DIRS = {
    ".git", ".svn", ".hg", "node_modules", "__pycache__", ".venv", "venv",
    "env", "dist", "build", ".next", ".nuxt", ".idea", ".vscode",
    "coverage", ".pytest_cache", ".mypy_cache", "target", "out", "bin",
    "obj", "vendor", "site-packages", "__MACOSX",
}
TEXT_EXT = {
    ".py", ".pyi", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".go",
    ".java", ".kt", ".rs", ".cs", ".rb", ".php", ".vue", ".svelte", ".html",
    ".css", ".scss", ".sql", ".sh", ".bat", ".ps1", ".json", ".jsonl",
    ".yaml", ".yml", ".toml", ".ini", ".cfg", ".txt", ".md", ".rst",
    ".xml", ".gradle", ".properties", ".env.example", ".gitignore",
}
LANG_EXT = {
    ".py": "Python", ".pyi": "Python",
    ".js": "JavaScript", ".jsx": "JavaScript", ".mjs": "JavaScript", ".cjs": "JavaScript",
    ".ts": "TypeScript", ".tsx": "TypeScript",
    ".go": "Go", ".java": "Java", ".kt": "Kotlin", ".rs": "Rust",
    ".cs": "C#", ".rb": "Ruby", ".php": "PHP", ".vue": "Vue",
    ".svelte": "Svelte", ".swift": "Swift", ".dart": "Dart",
    ".c": "C/C++", ".cpp": "C/C++", ".h": "C/C++", ".hpp": "C/C++",
}
MANIFESTS = [
    ("requirements.txt", "Python"), ("pyproject.toml", "Python"),
    ("setup.py", "Python"), ("Pipfile", "Python"),
    ("package.json", "Node.js"), ("go.mod", "Go"), ("pom.xml", "Java"),
    ("build.gradle", "Java"), ("Cargo.toml", "Rust"), ("Gemfile", "Ruby"),
    ("composer.json", "PHP"), ("*.csproj", "C#"),
]

MAX_FILES = 500
MAX_FILE_BYTES = 900 * 1024
MAX_TOTAL_BYTES = 12 * 1024 * 1024
MAX_ZIP_MEMBERS = 1500

CAPABILITIES = [
    ("rag", "检索 RAG", re.compile(
        r"(retriev|vector|embedding|faiss|chroma|milvus|qdrant|pgvector|"
        r"知识库|召回|检索|kb_|search_doc)", re.I)),
    ("tool", "工具调用", re.compile(
        r"(tool_call|function_call|tools\s*=|call_tool|invoke_tool|\bmcp\b|openapi)", re.I)),
    ("agent", "Agent 多步", re.compile(
        r"(react_|max_steps|\bplan\b|\bagent\b|tool_choice)", re.I)),
    ("memory", "记忆", re.compile(
        r"(memory|chat_history|\bhistory\b|\bsession\b|conversation)", re.I)),
    ("llm", "LLM 生成", re.compile(
        r"(openai|chat/completions|completions\b|\bllm\b|gpt-|claude|qwen|deepseek|prompt)", re.I)),
    ("external", "外部接口/数据库", re.compile(
        r"(requests\.|httpx|urllib|aiohttp|sqlite3|pymysql|psycopg|redis|smtplib|fetch\()", re.I)),
    ("ui", "前端/交互", re.compile(
        r"(streamlit|gradio|<html|frontend|\bvue\b|react-dom|createRoot)", re.I)),
]

FRAMEWORKS = [
    ("FastAPI", re.compile(r"(from\s+fastapi|import\s+fastapi|FastAPI\s*\()", re.I)),
    ("Flask", re.compile(r"(from\s+flask|import\s+flask|Flask\s*\()", re.I)),
    ("Django", re.compile(r"(from\s+django|import\s+django|django\.)", re.I)),
    ("Streamlit", re.compile(r"(import\s+streamlit|streamlit\s+as\s+st)", re.I)),
    ("Gradio", re.compile(r"(import\s+gradio|gradio\.)", re.I)),
    ("LangChain", re.compile(r"(langchain|LLMChain|RetrievalQA)", re.I)),
    ("OpenAI SDK", re.compile(r"(from\s+openai|import\s+openai|OpenAI\s*\()", re.I)),
    ("Express", re.compile(r"(require\(['\"]express['\"]\)|from\s+['\"]express['\"])", re.I)),
    ("Next.js", re.compile(r"(from\s+['\"]next/|require\(['\"]next/)", re.I)),
    ("React", re.compile(r"(from\s+['\"]react['\"]|require\(['\"]react['\"]\))", re.I)),
    ("Vue", re.compile(r"(from\s+['\"]vue['\"]|createApp\()", re.I)),
]


def _safe_rel(path):
    """把上传路径规整成安全的相对路径；越界或包含忽略目录返回 None。"""
    s = str(path or "").replace("\\", "/").strip()
    while s.startswith("./"):
        s = s[2:]
    s = s.lstrip("/")
    parts = [p for p in s.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        return None
    if any(p in IGNORE_DIRS for p in parts[:-1]):
        return None
    if parts[-1] in (".DS_Store", "Thumbs.db"):
        return None
    return "/".join(parts)


def _decode_b64(data):
    if not data:
        return b""
    try:
        return base64.b64decode(data, validate=False)
    except (binascii.Error, ValueError):
        return b""


def _new_project_dir(name=""):
    """项目目录名尽量短，避免 Windows 260 字符路径上限。"""
    PROJECTS.mkdir(parents=True, exist_ok=True)
    alphabet = "0123456789abcdefghijklmnopqrstuvwxyz"
    n = int(time.time() * 1000)
    chars = []
    while n:
        n, r = divmod(n, 36)
        chars.append(alphabet[r])
    pid = "p-" + "".join(reversed(chars))[-9:]
    p = PROJECTS / pid
    i = 2
    while p.exists():
        p = PROJECTS / ("%s-%d" % (pid, i))
        i += 1
    p.mkdir(parents=True)
    return p


def save_upload(files=None, zip_name=None, zip_b64=None):
    """把上传的文件或 zip 落盘到 workspace/projects/<id>/，并返回识别结果。"""
    raw_files = []
    total = 0
    skipped = []
    if zip_b64:
        blob = _decode_b64(zip_b64)
        if not blob:
            raise ValueError("zip 内容为空或解码失败")
        try:
            zf = zipfile.ZipFile(io.BytesIO(blob))
        except zipfile.BadZipFile:
            raise ValueError("这不是一个有效的 zip 文件")
        with zf:
            infos = [i for i in zf.infolist() if not i.is_dir()]
            if len(infos) > MAX_ZIP_MEMBERS:
                raise ValueError("zip 内文件过多（%d 个），最多支持 %d 个" % (len(infos), MAX_ZIP_MEMBERS))
            for info in infos:
                rel = _safe_rel(info.filename)
                if not rel:
                    skipped.append(info.filename)
                    continue
                if info.file_size > MAX_FILE_BYTES:
                    skipped.append(rel)
                    continue
                total += info.file_size
                if total > MAX_TOTAL_BYTES:
                    raise ValueError("zip 解压后总大小超过上限（约 12MB），请只保留源码目录")
                raw_files.append((rel, zf.read(info)))
    for f in files or []:
        if not isinstance(f, dict):
            continue
        rel = _safe_rel(f.get("path") or f.get("name"))
        if not rel:
            skipped.append(str(f.get("path") or ""))
            continue
        data = _decode_b64(f.get("data") or f.get("content_b64") or "")
        if len(data) > MAX_FILE_BYTES:
            skipped.append(rel)
            continue
        total += len(data)
        if total > MAX_TOTAL_BYTES:
            raise ValueError("上传内容总大小超过上限（约 12MB），请只保留源码目录")
        if len(raw_files) >= MAX_FILES:
            raise ValueError("文件数量超过上限（%d 个），请只保留源码目录" % MAX_FILES)
        raw_files.append((rel, data))
    if not raw_files:
        raise ValueError("没有收到可识别的源码文件（可能都被过滤或为空）")

    # 如果所有文件都在同一个顶层文件夹下（常见于压缩整个项目文件夹），去掉这一层，
    # 既让入口路径更短，也避免目录层级过深。
    tops = {rel.split("/")[0] for rel, _ in raw_files}
    if len(tops) == 1 and all("/" in rel for rel, _ in raw_files):
        raw_files = [(rel.split("/", 1)[1], data) for rel, data in raw_files]

    proj = _new_project_dir(zip_name or (files[0].get("path", "") if files else ""))
    for rel, data in raw_files:
        p = (proj / rel).resolve()
        try:
            p.relative_to(proj.resolve())
        except ValueError:
            skipped.append(rel)
            continue
        p.parent.mkdir(parents=True, exist_ok=True)
        try:
            p.write_bytes(data)
        except OSError:
            skipped.append(rel)
    info = detect_project(proj, display_name=Path(zip_name).stem if zip_name else "")
    info["skipped"] = skipped[:30]
    info["skipped_count"] = len(skipped)
    try:
        info["project_dir"] = str(proj.relative_to(ROOT)).replace("\\", "/")
    except ValueError:
        info["project_dir"] = str(proj)
    return info


def _read_text(path, limit=None):
    try:
        if path.suffix.lower() not in TEXT_EXT and path.name not in (
                "Dockerfile", "Makefile", "Procfile", "README", "LICENSE"):
            return None
        if path.stat().st_size > MAX_FILE_BYTES:
            return None
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _scan_manifest(root, files):
    found = []
    framework_hints = []
    entry_hints = []
    for name, lang in MANIFESTS:
        hits = list(root.rglob(name)) if "*" in name else ([root / name] if (root / name).exists() else [])
        for h in hits:
            if len(found) >= 12:
                break
            rel = str(h.relative_to(root)).replace("\\", "/")
            found.append({"file": rel, "language": lang})
            txt = _read_text(h) or ""
            if name == "package.json":
                try:
                    data = json.loads(txt)
                    deps = " ".join(list((data.get("dependencies") or {}).keys()) +
                                    list((data.get("devDependencies") or {}).keys()))
                    if deps:
                        framework_hints.append("Node 依赖：" + deps[:90])
                    scripts = data.get("scripts") or {}
                    if scripts.get("start"):
                        entry_hints.append("npm start → %s" % str(scripts.get("start"))[:80])
                except (json.JSONDecodeError, AttributeError):
                    pass
            elif name in ("requirements.txt", "pyproject.toml"):
                for kw in ("fastapi", "flask", "django", "streamlit", "gradio",
                           "langchain", "openai", "requests", "httpx", "faiss", "chromadb"):
                    if kw in txt.lower():
                        framework_hints.append(kw)
    return found, sorted(set(framework_hints)), entry_hints


def detect_project(root, display_name=""):
    """扫描项目目录，返回语言 / 框架 / 入口 / 能力信号。"""
    root = Path(root)
    files = []
    lang_counts = {}
    total_bytes = 0
    for p in root.rglob("*"):
        if not p.is_file():
            continue
        rel = str(p.relative_to(root)).replace("\\", "/")
        if any(part in IGNORE_DIRS for part in p.relative_to(root).parts):
            continue
        try:
            size = p.stat().st_size
        except OSError:
            continue
        total_bytes += size
        files.append((rel, p, size))
        ext = p.suffix.lower()
        if ext in LANG_EXT and ext not in (".html", ".css"):
            lang_counts[LANG_EXT[ext]] = lang_counts.get(LANG_EXT[ext], 0) + 1
    files.sort(key=lambda x: (-x[2], x[0]))
    languages = [{"name": k, "files": v} for k, v in
                 sorted(lang_counts.items(), key=lambda kv: (-kv[1], kv[0]))]
    total_src = sum(lang_counts.values()) or 1
    for l in languages:
        l["pct"] = round(l["files"] / total_src * 100)
    primary = languages[0]["name"] if languages else "未知"
    manifests, framework_hints, manifest_entries = _scan_manifest(root, files)

    # 入口候选：Python 顶层 respond / answer / main；JS 导出的同名函数；FastAPI/Flask app
    entries = []
    frameworks = []
    cap_hits = {k: [] for k, _, _ in CAPABILITIES}
    source_rel = []
    for rel, p, size in files:
        txt = _read_text(p)
        if not txt:
            continue
        source_rel.append(rel)
        for lang, pat in FRAMEWORKS:
            m = pat.search(txt)
            if m and lang not in frameworks:
                frameworks.append(lang)
        if p.suffix.lower() in (".py", ".pyi"):
            for m in re.finditer(r"^[ \t]*(?:async\s+)?def\s+(respond|answer|main)\s*\(", txt, re.M):
                line = txt.count("\n", 0, m.start()) + 1
                entries.append({
                    "path": rel, "function": m.group(1), "line": line,
                    "language": "Python", "score": 0.96 if m.group(1) == "respond" else 0.9,
                    "reason": "检测到可调用函数 %s(...)" % m.group(1),
                })
        elif p.suffix.lower() in (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"):
            for m in re.finditer(r"(?:export\s+(?:async\s+)?function|exports\.)\s*(respond|answer|main)\b", txt):
                line = txt.count("\n", 0, m.start()) + 1
                entries.append({
                    "path": rel, "function": m.group(1), "line": line,
                    "language": "JavaScript/TypeScript", "score": 0.82,
                    "reason": "检测到导出函数 %s" % m.group(1),
                })
            if "package.json" in rel:
                continue
        for key, _, pat in CAPABILITIES:
            if len(cap_hits[key]) >= 4:
                continue
            m = pat.search(txt)
            if m:
                line = txt.count("\n", 0, m.start()) + 1
                ls = txt.rfind("\n", 0, m.start()) + 1
                le = txt.find("\n", m.end())
                if le < 0:
                    le = len(txt)
                snippet = txt[ls:le].strip()[:56]
                cap_hits[key].append("%s:%d  %s" % (rel, line, snippet))

    capabilities = []
    for key, label, _ in CAPABILITIES:
        if cap_hits[key]:
            capabilities.append({"key": key, "label": label, "evidence": cap_hits[key][:3]})

    entries.sort(key=lambda x: (-x["score"], x["path"].count("/"), x["path"]))
    # 去重（同一路径同一函数）
    seen = set()
    uniq_entries = []
    for e in entries:
        k = (e["path"], e["function"])
        if k in seen:
            continue
        seen.add(k)
        uniq_entries.append(e)
    entries = uniq_entries[:8]

    adapter = {"type": "demo", "spec": "", "confidence": 0.25,
               "label": "保留内置示例", "needs_confirm": True,
               "reason": "没有找到可直接调用的入口函数，可保留示例或在高级设置里填 HTTP / 命令行等接入方式。"}
    chosen = entries[0] if entries else None
    if chosen and chosen["language"] == "Python":
        adapter = {
            "type": "python", "spec": chosen["path"], "confidence": chosen["score"],
            "label": "本地 Python 文件 · %s()" % chosen["function"],
            "needs_confirm": False,
            "reason": "自动读取 %s:%d 的 %s(...) 作为入口。" % (
                chosen["path"], chosen["line"], chosen["function"]),
        }
    elif chosen:
        adapter = {
            "type": "cli", "spec": "", "confidence": 0.4,
            "label": "检测到 %s 入口（需确认启动命令）" % chosen["language"],
            "needs_confirm": True,
            "reason": "入口 %s:%d 的 %s 无法直接被当前运行器调用，可在高级设置里用命令行或 HTTP 接入。" % (
                chosen["path"], chosen["line"], chosen["function"]),
        }
    elif frameworks:
        fw = frameworks[0]
        if fw in ("FastAPI", "Flask", "Django", "Streamlit", "Gradio"):
            adapter = {
                "type": "http", "spec": "", "confidence": 0.45,
                "label": "%s Web 服务（需填接口地址或启动命令）" % fw,
                "needs_confirm": True,
                "reason": "检测到 %s 框架，但还没有可自动调用的接口地址。" % fw,
            }
    for e in entries[:3]:
        e["adapter_ok"] = e["language"] == "Python"
    if not frameworks and framework_hints:
        frameworks = framework_hints[:4]

    signals = [c["label"] for c in capabilities]
    summary = "识别到 %s 项目，共 %d 个文件（%s）" % (
        primary, len(files), _human_size(total_bytes))
    if frameworks:
        summary += "，框架/依赖：" + "、".join(frameworks[:4])
    if capabilities:
        summary += "，能力信号：" + "、".join(c["label"] for c in capabilities)

    return {
        "project_dir": str(root.relative_to(ROOT)).replace("\\", "/") if _is_relative(root) else str(root),
        "name": display_name or root.name,
        "file_count": len(files),
        "total_bytes": total_bytes,
        "languages": languages,
        "primary_language": primary,
        "frameworks": frameworks[:6],
        "manifests": manifests,
        "entry_candidates": entries,
        "entry": chosen["path"] if chosen else "",
        "entry_function": chosen["function"] if chosen else "",
        "adapter": adapter,
        "capabilities": capabilities,
        "top_files": [{"path": rel, "size": size, "text": (p.suffix.lower() in TEXT_EXT)}
                      for rel, p, size in files[:12]],
        "manifest_entries": manifest_entries,
        "summary": summary,
        "scanned_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }


def _is_relative(p):
    try:
        Path(p).resolve().relative_to(ROOT.resolve())
        return True
    except ValueError:
        return False


def _human_size(n):
    n = float(n or 0)
    if n < 1024:
        return "%d B" % n
    if n < 1024 * 1024:
        return "%.1f KB" % (n / 1024)
    return "%.1f MB" % (n / 1024 / 1024)


def code_excerpt(root, entry="", limit=15000):
    """把项目中最有代表性的源码拼成一段给拆解器看，返回 (text, label)。"""
    root = Path(root)
    if not root.exists():
        return None, ""
    picked = []
    if entry:
        p = root / entry
        if p.exists():
            picked.append(p)
    cands = []
    for p in root.rglob("*"):
        if not p.is_file() or p in picked:
            continue
        if any(part in IGNORE_DIRS for part in p.relative_to(root).parts):
            continue
        if p.suffix.lower() not in (".py", ".js", ".ts", ".tsx", ".jsx", ".go", ".java", ".json", ".md"):
            continue
        try:
            if p.stat().st_size > 200000:
                continue
        except OSError:
            continue
        cands.append(p)
    cands.sort(key=lambda p: (-p.stat().st_size, str(p)))
    picked.extend(cands[:5])
    chunks, used = [], 0
    labels = []
    for p in picked:
        txt = _read_text(p)
        if not txt:
            continue
        rel = str(p.relative_to(root)).replace("\\", "/")
        remain = limit - used
        if remain <= 100:
            break
        body = txt[:min(len(txt), remain - 30)]
        chunks.append("# === %s ===\n%s" % (rel, body))
        labels.append(rel)
        used += len(body) + 20
    if not chunks:
        return None, ""
    label = labels[0] if len(labels) == 1 else "%s（共 %d 个文件）" % (labels[0], len(labels))
    return "\n\n".join(chunks), label


def clear_projects(keep=0):
    """可选清理旧上传项目（保留最近 keep 个），避免 workspace 膨胀。"""
    if not PROJECTS.exists():
        return
    dirs = sorted([p for p in PROJECTS.iterdir() if p.is_dir()],
                  key=lambda p: p.stat().st_mtime, reverse=True)
    for p in dirs[keep:]:
        try:
            import shutil
            shutil.rmtree(p)
        except OSError:
            pass