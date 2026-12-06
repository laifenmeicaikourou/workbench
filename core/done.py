"""今日提醒的「已完成」勾选，按天存一份。

data/done/2026-12-06.json → {"day": "...", "items": {"diary": "18:31:05"}}
第二天读的是新文件，所以不需要任何定时重置；旧文件只留最近 60 天。
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path

from .config import DATA_DIR

ROOT = DATA_DIR / "done"
KEEP_DAYS = 60


def _file(day: date | str | None = None) -> Path:
    if day is None:
        day = date.today()
    key = day.isoformat() if isinstance(day, date) else str(day)
    return ROOT / f"{key}.json"


def load(day: date | str | None = None) -> dict[str, str]:
    """当天已完成的项：{key: 勾选时刻}。"""
    path = _file(day)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    items = data.get("items") if isinstance(data, dict) else None
    return items if isinstance(items, dict) else {}


def done_keys(day: date | str | None = None) -> set[str]:
    return set(load(day).keys())


def set_done(key: str, done: bool = True, day: date | str | None = None) -> dict[str, str]:
    """勾上或取消。返回当天的完整清单。"""
    key = str(key or "").strip()
    if not key:
        raise ValueError("缺少提醒项名称")
    items = load(day)
    if done:
        items[key] = datetime.now().strftime("%H:%M:%S")
    else:
        items.pop(key, None)
    path = _file(day)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"day": path.stem, "items": items}
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    return items


def toggle(key: str, day: date | str | None = None) -> bool:
    """没勾就勾上、已勾就取消。返回勾选后的状态。"""
    want = key not in done_keys(day)
    set_done(key, want, day)
    return want


def prune(keep: int = KEEP_DAYS) -> list[str]:
    """只留最近 keep 天，返回删掉的文件名。手写文件不碰（只认 YYYY-MM-DD.json）。"""
    if not ROOT.exists():
        return []
    cutoff = date.today() - timedelta(days=keep)
    removed = []
    for path in sorted(ROOT.glob("*.json")):
        try:
            day = date.fromisoformat(path.stem)
        except ValueError:
            continue
        if day < cutoff:
            try:
                path.unlink()
                removed.append(path.name)
            except OSError:
                pass
    return removed


def summary(keys: list[str] | None = None, day: date | str | None = None) -> dict:
    """给首页用：今天勾了几项 / 共几项。"""
    got = done_keys(day)
    total = len(keys) if keys is not None else 0
    hit = len([k for k in keys if k in got]) if keys is not None else len(got)
    return {"day": _file(day).stem, "done": hit, "total": total, "keys": sorted(got)}
