"""把日记追加到腾讯文档末尾。

依赖宿主注入的腾讯文档凭据（WorkBuddy 连接器），通过官方 skill 的 tencentdocs.py 调用：
    python tencentdocs.py tdoc_call doc-mcp <tool> '<json>'

无凭据时不报假成功，只返回失败原因，让调用方把记录留在待同步队列。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

SKILL_HINT = "tencentdocs"

# 英文/机器错误 → 人能看懂的一句话。原始信息附在括号里，便于排查但不影响阅读。
MSG_NO_TOKEN = ("当前网页服务拿不到腾讯文档登录票据（说明它不是在工作台会话里启动的）。"
                "记录已安全存在本地，等管家同步即可")
MSG_NO_REPLY = "当前进程连不上腾讯文档网关，没有收到任何回包"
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


def _run(cfg: dict, *args: str) -> tuple[int, str]:
    skill = find_skill_dir(((cfg.get("tencent_docs") or {}).get("skill_dir") or ""))
    if skill is None:
        return 127, "ERROR:skill_not_found"
    py = (cfg.get("tencent_docs") or {}).get("python") or sys.executable or "python"
    try:
        proc = subprocess.run(
            [py, "tencentdocs.py", *args],
            cwd=str(skill), capture_output=True, text=True, encoding="utf-8", timeout=90,
        )
    except subprocess.TimeoutExpired:
        return 124, "ERROR:timeout"
    except OSError as exc:
        return 126, f"ERROR:spawn_failed({exc})"
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def call(cfg: dict, service: str, tool: str, args: dict) -> dict:
    """调用一个 MCP 工具，返回解析后的内容字典。"""
    code, out = _run(cfg, "tdoc_call", service, tool, json.dumps(args, ensure_ascii=False))
    out = out.strip()
    if out.startswith("ERROR:"):
        raise RuntimeError(out)
    if not out:
        # 空回包=请求根本没落到服务端（网关不通/代理拦截），CLI 在这条路径上不打印任何东西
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


def append_entry(cfg: dict, file_id: str, blocks: list[dict], body_fmt: dict | None = None) -> dict:
    """按给定的段落序列追加到文档末尾。

    blocks 每项：{"text": 段落文本, "level": "1"=标题/"0"=正文, "fmt": 文本格式字典}

    走 batch_write（2026-12-06 实测结论）：
    - 一次调用写入全部段落，每段是**独立段落**，服务端按块序推导位置、整批原子；
    - 早前用「\\n 合并成一段」省时间，实测腾讯文档不把 \\n 渲染成换行，整篇挤成一行，已废弃；
    - 实测 16 段约 3.5 秒，比逐段插入（约 30 秒）快一个数量级。
    """
    fmt_default = body_fmt or {"bold": False, "font_size": 10.5, "font_family": "宋体"}
    batch = []
    for block in blocks:
        args = {"text": block.get("text", ""), "level": str(block.get("level", "0")),
                "text_format": block.get("fmt") or fmt_default}
        batch.append({"block": "paragraph",
                      "calls": [{"tool": "insert_paragraph_with_text", "args": args}]})

    payload: dict = {"file_id": file_id, "blocks": batch}
    if not cfg.get("tencent_docs", {}).get("batch_append_to_end"):
        payload["idx"] = tail_index(cfg, file_id)  # 保留旧行为：显式给末尾坐标
    resp = call(cfg, "doc-mcp", "batch_write", payload)
    return {"paragraphs": [b.get("text", "") for b in blocks],
            "anchors": resp.get("anchors") or []}
