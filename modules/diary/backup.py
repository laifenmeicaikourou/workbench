"""日记备份：线上文档打全文快照，本地记录打原样副本。全部只读，不改远端一个字。

为什么两样都备——它们互为镜像：
- 线上快照（auto-*.txt）是给人看的：文档被人误删、误改、格式被顶回去时，能照着捞回来；
- 本地副本（local-*.jsonl）是数据原样：线上出任何事，都能从这份 JSON 重新写回文档。

什么时候备：
- 每天第一次写入腾讯文档之前自动备一次（写入是唯一会改变远端的动作，改之前先留底）；
- 也可以手动跑 `python workbench.py backup`。
同一天不重复备，要重备加 `-f`。

保留策略：只保留最近 KEEP 份 auto-* 与 local-*；手打的 before-* / diary-fulltext-* 永不自动删。
"""
from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path

from core import storage
from core.config import module_cfg

from . import sync_openapi as oa

DIR = Path(__file__).resolve().parents[2] / "data" / "diary" / "backup"
ONLINE_PREFIX = "auto-"
LOCAL_PREFIX = "local-"
DEFAULT_KEEP = 30


def _keep(cfg: dict) -> int:
    try:
        return max(int(module_cfg(cfg, "diary").get("backup_keep") or DEFAULT_KEEP), 3)
    except (TypeError, ValueError):
        return DEFAULT_KEEP


def _dir() -> Path:
    DIR.mkdir(parents=True, exist_ok=True)
    return DIR


def _stamp() -> str:
    return f"{datetime.now():%Y%m%d-%H%M%S}"


def _today_tag() -> str:
    return f"{date.today():%Y%m%d}"


def snapshot_online(cfg: dict) -> dict:
    """线上文档全文快照。文件里只有文档原文，不加任何版头版尾。"""
    lines = oa.read_paragraphs(cfg)
    text = "\n".join(lines)
    path = _dir() / f"{ONLINE_PREFIX}{_stamp()}.txt"
    path.write_text(text, encoding="utf-8")
    return {"ok": True, "path": str(path), "paragraphs": len(lines), "chars": len(text)}


def snapshot_local(cfg: dict) -> dict:
    """本地记录副本：inbox 与 synced 的原始 JSON 各一行，一字不改。"""
    rows = storage.list_records("diary", storage.SYNCED) + storage.list_records("diary", storage.INBOX)
    rows.sort(key=lambda r: (r.get("date", ""), r.get("created_at", "")))
    path = _dir() / f"{LOCAL_PREFIX}{_stamp()}.jsonl"
    with path.open("w", encoding="utf-8") as fp:
        for row in rows:
            fp.write(json.dumps(row, ensure_ascii=False) + "\n")
    return {"ok": True, "path": str(path), "records": len(rows)}


def prune(cfg: dict, keep: int | None = None) -> list[str]:
    """只清理 auto-* / local-*，按修改时间留最新 keep 份。手打快照一律不碰。"""
    keep = keep or _keep(cfg)
    removed: list[str] = []
    for prefix, suffix in ((ONLINE_PREFIX, ".txt"), (LOCAL_PREFIX, ".jsonl")):
        group = sorted((p for p in _dir().glob(f"{prefix}*{suffix}") if p.is_file()),
                       key=lambda p: p.stat().st_mtime, reverse=True)
        for old in group[keep:]:
            try:
                old.unlink()
                removed.append(old.name)
            except OSError:
                pass
    return removed


def has_today() -> bool:
    tag = _today_tag()
    return any(_dir().glob(f"{ONLINE_PREFIX}{tag}*.txt"))


def run(cfg: dict, force: bool = False) -> dict:
    """跑一轮备份。线上失败不拦本地：本地副本一定会留，失败原因如实回报。"""
    started = datetime.now()
    result: dict = {"ok": True, "skipped": False, "online": None, "local": None,
                    "removed": [], "elapsed": 0.0}

    if not force and has_today():
        result.update(skipped=True, message=f"今天已经备过了（{_today_tag()}），要重备加 -f")
        return result

    try:
        result["online"] = snapshot_online(cfg)
    except Exception as exc:  # noqa: BLE001 - 线上读不到就只留本地，别让备份整体失败
        result["ok"] = False
        result["online_error"] = oa.humanize(exc)

    try:
        result["local"] = snapshot_local(cfg)
    except Exception as exc:  # noqa: BLE001
        result["ok"] = False
        result["local_error"] = f"本地副本没写成：{type(exc).__name__}: {exc}"

    result["removed"] = prune(cfg)
    result["elapsed"] = round((datetime.now() - started).total_seconds(), 1)

    bits: list[str] = []
    if result["online"]:
        bits.append(f"线上全文 {result['online']['paragraphs']} 段 {result['online']['chars']} 字")
    else:
        bits.append(f"线上快照没成（{result.get('online_error')}）")
    if result["local"]:
        bits.append(f"本地副本 {result['local']['records']} 条")
    else:
        bits.append(f"本地副本没成（{result.get('local_error')}）")
    if result["removed"]:
        bits.append(f"清掉旧备份 {len(result['removed'])} 份")
    result["message"] = "；".join(bits) + f"（{result['elapsed']} 秒）"
    return result


def ensure_daily(cfg: dict) -> dict:
    """写入前的自动备份钩子：绝不抛异常，绝不影响写入本身。"""
    try:
        return run(cfg)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "online": None, "local": None,
                "message": f"写入前的自动备份没跑成（{type(exc).__name__}: {exc}），不影响写入"}


def summary(cfg: dict) -> dict:
    """给首页看的备份摘要：今日备没备、最近一次多大、留了几份。"""
    auto = sorted(_dir().glob(f"{ONLINE_PREFIX}*.txt"), key=lambda p: p.stat().st_mtime, reverse=True)
    local = sorted(_dir().glob(f"{LOCAL_PREFIX}*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    last: dict = {}
    if auto:
        try:
            text = auto[0].read_text(encoding="utf-8")
            lines = text.split("\n")
            last = {"name": auto[0].name,
                    "time": f"{datetime.fromtimestamp(auto[0].stat().st_mtime):%m-%d %H:%M}",
                    "paragraphs": len(lines),
                    "chars": len(text.replace("\n", ""))}
        except OSError:
            last = {"name": auto[0].name, "time": "", "paragraphs": 0, "chars": 0}
    recent = []
    for p in sorted(_dir().glob("*"), key=lambda x: x.stat().st_mtime, reverse=True):
        if not p.is_file() or not (p.name.startswith(ONLINE_PREFIX) or p.name.startswith(LOCAL_PREFIX)):
            continue
        recent.append({"name": p.name,
                       "kind": "线上全文" if p.name.startswith(ONLINE_PREFIX) else "本地副本",
                       "time": f"{datetime.fromtimestamp(p.stat().st_mtime):%m-%d %H:%M}",
                       "kb": round(p.stat().st_size / 1024, 1)})
        if len(recent) >= 6:
            break

    manual = [p for p in _dir().glob("*.txt") if not p.name.startswith(ONLINE_PREFIX)]
    return {"has_today": has_today(), "keep": _keep(cfg),
            "auto_count": len(auto), "local_count": len(local), "last": last,
            "recent": recent, "manual_count": len(manual)}


def listing(cfg: dict) -> dict:
    """现有备份清单，供命令行查看。"""
    rows = []
    for p in sorted(_dir().glob("*"), key=lambda x: x.stat().st_mtime, reverse=True):
        if not p.is_file():
            continue
        kind = ("自动·线上" if p.name.startswith(ONLINE_PREFIX)
                else "自动·本地" if p.name.startswith(LOCAL_PREFIX)
                else "手打")
        rows.append({"name": p.name, "kind": kind,
                     "size": p.stat().st_size,
                     "time": f"{datetime.fromtimestamp(p.stat().st_mtime):%Y-%m-%d %H:%M}"})
    return {"dir": str(_dir()), "keep": _keep(cfg), "files": rows}
