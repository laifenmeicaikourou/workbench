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


def _next_index(resp: dict, fallback: int) -> int:
    for key in ("next_index", "nextIndex"):
        if isinstance(resp.get(key), int):
            return resp[key]
    inner = resp.get("data")
    if isinstance(inner, dict):
        for key in ("next_index", "nextIndex"):
            if isinstance(inner.get(key), int):
                return inner[key]
    return fallback


def append_entry(cfg: dict, file_id: str, date_line: str, sections: list[tuple[str, str]]) -> dict:
    """按「日期 Heading1 + 各段正文」结构追加到文档末尾。"""
    idx = tail_index(cfg, file_id)
    start = idx

    resp = call(cfg, "doc-mcp", "insert_paragraph_with_text",
                {"file_id": file_id, "idx": idx, "text": date_line, "level": "1"})
    idx = _next_index(resp, idx + len(date_line) + 1)

    written: list[str] = []
    for name, body in sections:
        body = (body or "").strip()
        text = f"{name}：{body}" if body else f"{name}："
        resp = call(cfg, "doc-mcp", "insert_paragraph_with_text",
                    {"file_id": file_id, "idx": idx, "text": text, "level": "0"})
        idx = _next_index(resp, idx + len(text) + 1)
        written.append(text)

    return {"from_index": start, "next_index": idx, "date": date_line, "paragraphs": written}
