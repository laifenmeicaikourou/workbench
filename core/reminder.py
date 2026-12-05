"""提醒：把各模块的提醒项汇总成一份当日提醒。不联网、不阻塞。"""
from __future__ import annotations

from datetime import datetime

from . import storage
from .registry import enabled_modules


def collect(cfg: dict) -> list[dict]:
    items: list[dict] = []
    for name, spec in enabled_modules(cfg).items():
        fn = spec.get("reminder")
        if not callable(fn):
            continue
        try:
            item = fn(cfg)
        except Exception as exc:  # 单个模块报错不拖垮整份提醒
            item = {"text": f"提醒项生成失败：{exc}", "href": ""}
        item.setdefault("module", name)
        item.setdefault("title", spec.get("title", name))
        item.setdefault("time", (cfg.get("reminders") or {}).get(name) or spec.get("default_time") or "")
        items.append(item)
    return items


def render_text(cfg: dict) -> str:
    now = datetime.now()
    lines = [f"工作台提醒 {now:%Y-%m-%d %H:%M}"]
    for item in collect(cfg):
        when = f"[{item['time']}] " if item.get("time") else ""
        lines.append(f"- {when}{item['title']}：{item['text']}")
        if item.get("href"):
            lines.append(f"  {item['href']}")
    return "\n".join(lines)


def status(cfg: dict) -> list[dict]:
    """给网页用的提醒快照，含待处理计数。"""
    out = []
    for name, spec in enabled_modules(cfg).items():
        fn = spec.get("reminder")
        item = fn(cfg) if callable(fn) else {"text": ""}
        item["module"] = name
        item["title"] = spec.get("title", name)
        item["time"] = (cfg.get("reminders") or {}).get(name) or spec.get("default_time") or ""
        item["pending"] = len(storage.list_records(name, storage.INBOX))
        out.append(item)
    return out
