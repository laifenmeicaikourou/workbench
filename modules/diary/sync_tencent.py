"""把日记追加到腾讯文档末尾。

依赖宿主注入的腾讯文档凭据（WorkBuddy 连接器），通过官方 skill 的 tencentdocs.py 调用：
    python tencentdocs.py tdoc_call doc-mcp <tool> '<json>'

无凭据时不报假成功，只返回失败原因，让调用方把记录留在待同步队列。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

SKILL_HINT = "tencentdocs"
# 字体分工（2026-12-06 实测结论）：字母数字用新罗马，其余（中文、中文标点、全角、
# 空格、半角标点、Tab）用宋体。半角空格留在宋体，是为了保住条目里靠空格调出的列对齐。
FONT_CJK = "宋体"
FONT_LATIN = "Times New Roman"
_ALNUM_RE = re.compile(r"[A-Za-z0-9]+")
DEBUG_LOG = Path(__file__).resolve().parents[2] / "data" / "sync-debug.log"
# 宿主会话凭据的本地副本：网页服务由双击 start.bat 启动时，环境里没有
# CODEBUDDY_MCP_CONFIG，腾讯文档 CLI 会直接 ERROR:no_token。把凭据落在这个文件里，
# 由 workbench.py save-cred 在会话内刷新，服务侧读出来注入子进程即可。
CRED_FILE = Path(__file__).resolve().parents[2] / "data" / "mcp-config.json"
# 凭据台账：记录何时导出、最后一次成功写入的时间。凭据会不会失效没人能提前知道，
# 但"导出于哪一刻、上次成功是哪一刻"是能记下来的——把不确定变成可观察。
CRED_META = Path(__file__).resolve().parents[2] / "data" / "cred-meta.json"

# 英文/机器错误 → 人能看懂的一句话。原始信息附在括号里，便于排查但不影响阅读。
MSG_NO_TOKEN = ("当前网页服务拿不到腾讯文档登录票据（说明它不是在工作台会话里启动的）。"
                "记录已安全存在本地，等管家同步即可")
MSG_NO_REPLY = "当前进程连不上腾讯文档网关，没有收到任何回包"
MSG_SANDBOX = ("这个网页服务没有启动子进程的权限（它是从助手会话里起的）。"
               "把服务关掉，双击项目里的 start.bat 重开一次就能正常同步；记录已安全存在本地")
MSG_HTTP = "腾讯文档网关访问失败"
MSG_TIMEOUT = "写腾讯文档超时"
MSG_SPAWN = "调不起腾讯文档客户端脚本"


def humanize(exc: Exception | str) -> str:
    """把底层异常翻译成一句可读的话，保留原始特征方便排查。"""
    raw = str(exc) if not isinstance(exc, str) else exc
    text = raw.strip()
    low = text.lower()

    if "no_token" in low:
        head = MSG_NO_TOKEN
    elif "exit=5" in text or "sandbox" in low or "子进程被系统拒绝" in text:
        head = MSG_SANDBOX
    elif text.startswith("空回包") or "no reply" in low:
        head = MSG_NO_REPLY
    elif "http_failed" in low or "连接" in text and "拒绝" in text:
        head = MSG_HTTP
    elif "timeout" in low:
        head = MSG_TIMEOUT
    elif "spawn_failed" in low or "skill_not_found" in low:
        head = MSG_SPAWN
    else:
        head = "写回腾讯文档失败"

    tail = f"（原始：{text[:120]}）" if text and text[:60] not in head else ""
    return (head + tail)[:300]


def find_skill_dir(override: str = "") -> Path | None:
    """定位 tencent-docs skill 目录（含 tencentdocs.py）。"""
    cands: list[Path] = []
    if override:
        cands.append(Path(override))
    env = os.environ.get("TENCENT_DOCS_SKILL_DIR")
    if env:
        cands.append(Path(env))
    base = Path.home() / ".workbuddy" / "plugins"
    if base.exists():
        cands.extend(sorted(base.glob(f"**/skills/tencent-docs"), key=lambda p: p.stat().st_mtime, reverse=True))
    for c in cands:
        if (c / "tencentdocs.py").exists():
            return c
    return None


_PROXY_KEYS = ("http_proxy", "https_proxy", "all_proxy")


def _debug(msg: str) -> None:
    """写排查日志；日志失败绝不影响主流程。"""
    try:
        DEBUG_LOG.parent.mkdir(parents=True, exist_ok=True)
        with DEBUG_LOG.open("a", encoding="utf-8") as fp:
            fp.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}\n")
    except Exception:
        pass


def _build_env(strip_proxy: bool) -> dict | None:
    """组装子进程环境：按需去代理 + 补上落盘的会话凭据。

    返回 None 表示直接继承父进程环境（最省事，也是会话内调用的常态）。
    """
    env = dict(os.environ)
    changed = False
    if strip_proxy:
        env = {k: v for k, v in env.items() if k.lower() not in _PROXY_KEYS}
        changed = True
    if not env.get("CODEBUDDY_MCP_CONFIG") and CRED_FILE.exists():
        try:
            cred = CRED_FILE.read_text(encoding="utf-8").strip()
        except OSError:
            cred = ""
        if cred:
            env["CODEBUDDY_MCP_CONFIG"] = cred
            changed = True
    return env if changed else None


def _python_path(cfg: dict) -> str:
    """解析解释器路径：优先用当前进程自己的绝对路径，别把成败交给 PATH。"""
    raw = ((cfg.get("tencent_docs") or {}).get("python") or "").strip()
    if raw and os.path.isabs(raw) and Path(raw).exists():
        return raw
    return sys.executable or raw or "python"


def _spawn(py: str, skill: Path, args: tuple[str, ...], env: dict | None) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            [py, "tencentdocs.py", *args],
            cwd=str(skill), capture_output=True, text=True, encoding="utf-8",
            timeout=90, env=env,
            # 服务由隐藏窗口启动时 stdin 可能是无效句柄，子进程继承会直接死在启动阶段
            # （表现为 exit=5、零输出，看着像"网关不通"，其实根本没发请求）。
            stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        return 124, "ERROR:timeout"
    except OSError as exc:
        return 126, f"ERROR:spawn_failed({exc})"
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def _run(cfg: dict, *args: str) -> tuple[int, str]:
    skill = find_skill_dir(((cfg.get("tencent_docs") or {}).get("skill_dir") or ""))
    if skill is None:
        return 127, "ERROR:skill_not_found"
    py = _python_path(cfg)

    code, out = _spawn(py, skill, tuple(args), _build_env(False))
    # 空回包 + 非零退出 = 子进程在请求前就挂了，它在这条路上什么也不打印。
    # 不管有没有代理，都清掉代理再试一次：这类失败多半出在本地环境上，
    # 一次重试几乎没有代价，却能挡掉"服务被环境悄悄拖死"这类哑故障。
    if code != 0 and not out.strip():
        first = code
        code, out = _spawn(py, skill, tuple(args), _build_env(True))
        _debug(f"{args[:2]} 空回包重试 first_exit={first} second_exit={code} "
               f"py={py} exists={Path(py).exists()} skill={skill} cwd={os.getcwd()} "
               f"cred={'环境' if os.environ.get('CODEBUDDY_MCP_CONFIG') else ('文件' if CRED_FILE.exists() else '无')} "
               f"has_out={bool(out.strip())} out={out.strip()[:200]!r}")
    return code, out


def call(cfg: dict, service: str, tool: str, args: dict) -> dict:
    """调用一个 MCP 工具，返回解析后的内容字典。"""
    code, out = _run(cfg, "tdoc_call", service, tool, json.dumps(args, ensure_ascii=False))
    out = out.strip()
    if out.startswith("ERROR:"):
        raise RuntimeError(out)
    if not out:
        # 空回包=请求根本没落到服务端。exit=5 是 Windows 的 ACCESS_DENIED：
        # 子进程连启动都被拒（服务从受限的会话里起来的），跟网关无关。
        if code == 5:
            raise RuntimeError("子进程被系统拒绝启动(exit=5)")
        raise RuntimeError(f"空回包(exit={code})")
    try:
        envelope = json.loads(out)
    except json.JSONDecodeError:
        raise RuntimeError(f"非 JSON 回包：{out[:300]}")
    if "error" in envelope:
        raise RuntimeError(f"接口报错：{json.dumps(envelope['error'], ensure_ascii=False)[:300]}")
    result = envelope.get("result") or {}
    chunks = result.get("content") or []
    text = "".join(c.get("text", "") for c in chunks if isinstance(c, dict))
    if not text:
        return {}
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {"_text": text}


def save_cred() -> dict:
    """把当前会话的凭据落到 data/mcp-config.json，供独立启动的服务使用。

    只在助手会话里跑（那里环境带 CODEBUDDY_MCP_CONFIG）。凭据有时效，
    过期后再跑一次即可。
    """
    raw = (os.environ.get("CODEBUDDY_MCP_CONFIG") or "").strip()
    if not raw:
        return {"ok": False, "message": "当前环境没有会话凭据，请在助手会话里运行本命令"}
    try:
        CRED_FILE.parent.mkdir(parents=True, exist_ok=True)
        CRED_FILE.write_text(raw, encoding="utf-8")
        try:
            CRED_FILE.chmod(0o600)
        except OSError:
            pass
    except OSError as exc:
        return {"ok": False, "message": f"写入失败：{exc}"}
    _save_meta(exported_at=datetime.now().isoformat(timespec="seconds"))
    return {"ok": True,
            "message": f"凭据已保存（{CRED_FILE.stat().st_size} 字节）。"
                       f"在有效期内，双击启动的服务也能直接同步；过期后重跑一次本命令"}


def cred_meta() -> dict:
    """读取凭据台账（导出时间 / 上次成功时间）。"""
    try:
        data = json.loads(CRED_META.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_meta(**kw) -> None:
    meta = cred_meta()
    meta.update(kw)
    try:
        CRED_META.parent.mkdir(parents=True, exist_ok=True)
        CRED_META.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass


def record_success() -> None:
    """记下这次写入成功的时间，用来判断凭据到底撑了多久。"""
    _save_meta(last_ok=datetime.now().isoformat(timespec="seconds"))


def doctor(cfg: dict) -> dict:
    """检查凭据与 skill 是否就绪。"""
    skill = find_skill_dir(((cfg.get("tencent_docs") or {}).get("skill_dir") or ""))
    if skill is None:
        return {"ok": False, "reason": "找不到 tencentdocs.py（skill 目录未定位）"}
    code, out = _run(cfg, "tdoc_init")
    ok = "READY" in out
    return {"ok": ok, "skill_dir": str(skill), "detail": out.strip()[:300]}


def probe(cfg: dict) -> dict:
    """探测本进程现在能不能写腾讯文档（不写任何数据）。

    返回 {"can_write": bool, "reason": 机器标记, "hint": 人话}
    页面用它在加载时就把「能不能写」说清楚，而不是等提交后弹一句看不懂的报错。
    """
    skill = find_skill_dir(((cfg.get("tencent_docs") or {}).get("skill_dir") or ""))
    if skill is None:
        return {"can_write": False, "reason": "skill_not_found", "hint": MSG_SPAWN}
    code, out = _run(cfg, "tdoc_init")
    out = out.strip()
    if "READY" in out:
        return {"can_write": True, "reason": "ready", "hint": "可以写入腾讯文档"}
    if "no_token" in out:
        return {"can_write": False, "reason": "no_token", "hint": MSG_NO_TOKEN}
    if not out:
        if code == 5:
            return {"can_write": False, "reason": "sandbox", "hint": MSG_SANDBOX}
        return {"can_write": False, "reason": "no_reply", "hint": MSG_NO_REPLY}
    return {"can_write": False, "reason": "other", "hint": humanize(out)}


def tail_index(cfg: dict, file_id: str) -> int:
    """返回文档最后一个节点的 end_index，作为追加位置。"""
    head = call(cfg, "doc-mcp", "resolve_document_structure",
                {"file_id": file_id, "mode": "compact", "limit": 1, "offset": 0})
    total = int(((head.get("pagination") or {}).get("total_nodes")) or 0)
    if total <= 0:
        raise RuntimeError("拿不到文档节点总数")
    tail = call(cfg, "doc-mcp", "resolve_document_structure",
                {"file_id": file_id, "mode": "compact", "limit": 3, "offset": max(total - 3, 0)})
    nodes = tail.get("nodes") or []
    # 顶部 Title 节点可能不带 end_index，取所有带坐标节点的最大值
    ends = [int(n["end_index"]) for n in nodes if isinstance(n.get("end_index"), int)]
    if not ends:  # 空文档：从文档开头插入
        return 1
    return max(ends)


def split_runs(text: str, fmt: dict | None) -> list[dict]:
    """把一段文本按字符类型切成片段：字母数字用新罗马，其余用宋体。

    为什么不在写入后再统一刷：接口一次调用只能给一个字体名，整段设宋体时数字和
    英文会一起变宋体；实测「按范围设字体」能落到片段级别，所以写入时就分流，
    新记录一步到位，不必事后再跑一遍全文。
    """
    base = dict(fmt or {})
    if not text:
        return []
    out: list[dict] = []

    def push(seg: str, font: str) -> None:
        out.append({"type": "text", "text": seg, "format": {**base, "font_family": font}})

    pos = 0
    for m in _ALNUM_RE.finditer(text):
        if m.start() > pos:
            push(text[pos:m.start()], FONT_CJK)
        push(m.group(), FONT_LATIN)
        pos = m.end()
    if pos < len(text):
        push(text[pos:], FONT_CJK)
    return out


def append_entry(cfg: dict, file_id: str, blocks: list[dict], body_fmt: dict | None = None) -> dict:
    """按给定的段落序列追加到文档末尾。

    blocks 每项：{"text": 段落文本, "level": "1"=标题/"0"=正文, "fmt": 文本格式字典}

    走 batch_write（2026-12-06 实测结论）：
    - 一次调用写入全部段落，每段是**独立段落**，服务端按块序推导位置、整批原子；
    - 早前用「\\n 合并成一段」省时间，实测腾讯文档不把 \\n 渲染成换行，整篇挤成一行，已废弃；
    - 实测 16 段约 3.5 秒，比逐段插入（约 30 秒）快一个数量级；
    - 段用 runs 写入（而非整段 text_format），中文宋体与数字新罗马一次到位。
    """
    fmt_default = body_fmt or {"bold": False, "font_size": 12, "font_family": FONT_CJK}
    batch = []
    title_fmt: dict = {}
    for i, block in enumerate(blocks):
        text = block.get("text", "")
        fmt = block.get("fmt") or fmt_default
        level = str(block.get("level", "0"))
        runs = split_runs(text, fmt)
        if runs:
            args: dict = {"runs": runs, "level": level}
        else:  # 空段落：插入段落分隔符，不能给空 runs
            args = {"text": "", "level": level}
        if i == 0 and level == "1":
            title_fmt = fmt
        batch.append({"block": "paragraph",
                      "calls": [{"tool": "insert_paragraph_with_text", "args": args}]})

    payload: dict = {"file_id": file_id, "blocks": batch}
    if not cfg.get("tencent_docs", {}).get("batch_append_to_end"):
        payload["idx"] = tail_index(cfg, file_id)  # 保留旧行为：显式给末尾坐标
    resp = call(cfg, "doc-mcp", "batch_write", payload)
    anchors = resp.get("anchors") or []

    # 日期标题按 Heading1 插入时，字号会被标题样式顶回去（实测 15pt 写成 24pt），
    # 内容已落盘，所以这里按新段落的稳定 id 补一次字号，失败不影响已写入的内容。
    if title_fmt and anchors:
        try:
            call(cfg, "doc-mcp", "update_text_property",
                 {"file_id": file_id, "paragraph_ids": [anchors[0]],
                  "property": {"font_size": title_fmt.get("font_size") or 15}})
        except Exception as exc:  # noqa: BLE001 - 兜底：格式差一点好过整条记录失败
            _debug(f"标题字号修正失败 anchors={anchors[:1]} err={exc}")

    return {"paragraphs": [b.get("text", "") for b in blocks], "anchors": anchors}
