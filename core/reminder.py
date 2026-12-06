"""提醒：把各模块的提醒项汇总成一份当日提醒。不联网、不阻塞。"""
from __future__ import annotations

from datetime import datetime

from . import done as done_store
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
    items.extend(standalone(cfg, {str(i.get("module")) for i in items}))
    return items


def standalone(cfg: dict, skip: set[str] | None = None) -> list[dict]:
    """配置里直接写的提醒项，不需要打开对应模块。

    用途：记账这类「只在别处记、这里只想被催一句」的事，开着模块会多一个用不到的
    页面。已启用的同名模块优先，避免同一条提醒出现两次。
    """
    skip = skip or set()
    out: list[dict] = []
    for raw in cfg.get("standalone_reminders") or []:
        if not isinstance(raw, dict):
            continue
        key = str(raw.get("key") or raw.get("title") or "").strip()
        if not key or key in skip:
            continue
        out.append({
            "module": key,
            "title": raw.get("title") or key,
            "text": raw.get("text") or "",
            "href": raw.get("href") or "",
            "time": raw.get("time") or (cfg.get("reminders") or {}).get(key) or "",
            "standalone": True,
        })
    return out


def render_text(cfg: dict) -> str:
    now = datetime.now()
    got = done_store.done_keys()
    lines = [f"工作台提醒 {now:%Y-%m-%d %H:%M}"]
    for item in collect(cfg):
        when = f"[{item['time']}] " if item.get("time") else ""
        mark = "✓ " if str(item.get("module")) in got else ""
        tail = "（已勾完成）" if mark else ""
        lines.append(f"- {mark}{when}{item['title']}：{item['text']}{tail}")
        if item.get("href"):
            lines.append(f"  {item['href']}")
    return "\n".join(lines)


def status(cfg: dict) -> list[dict]:
    """给网页用的提醒快照，含待处理计数与今日是否已勾。"""
    got = done_store.load()
    out = []
    for name, spec in enabled_modules(cfg).items():
        fn = spec.get("reminder")
        if not callable(fn):
            continue          # 没有提醒的模块（如科技热点、GitHub 热门）不进提醒清单，别留一行空白
        item = fn(cfg)
        item["module"] = name
        item["title"] = spec.get("title", name)
        item["time"] = (cfg.get("reminders") or {}).get(name) or spec.get("default_time") or ""
        item["pending"] = len(storage.list_records(name, storage.INBOX))
        out.append(item)
    for item in standalone(cfg, {str(i.get("module")) for i in out}):
        item["pending"] = 0
        out.append(item)
    for item in out:
        item["key"] = str(item.get("module") or item.get("title") or "")
        item["done"] = item["key"] in got
        item["done_at"] = got.get(item["key"], "")
    return out
