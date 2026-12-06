"""GitHub 热门：官方 Trending 的日 / 周 / 月涨星榜。

数据不在这个模块里抓：抓取的那一大团（热搜、厂商模型、资讯、三榜、翻译）
已经写在 modules/tech/module.py，共用 data/tech/cache.json。
这里只做两件事——从同一份缓存里切出三榜，刷新时委托给 tech.refresh。

为什么不各抓一份：GitHub Trending 一天点几次就会被限流，两份缓存还会出现
「科技页说日榜 10 个、GitHub 页说 0 个」这种自相矛盾。一份缓存、两处切片的
唯一代价是点 GitHub 页的「抓取最新」会顺带把热搜也刷了（几十 KB 的事）。

「全球趋势榜里的国产模型」不在这儿：它讲的是国产模型的名次，
已经挪回科技热点页，贴在国产厂商动态下面。
"""
from __future__ import annotations

from modules.tech import module as tech

_BOARD_KEYS = ("daily", "weekly", "monthly",
               "daily_note", "weekly_note", "monthly_note")


def _slice(d: dict) -> dict:
    """从科技模块的整份结果里切出 GitHub 相关字段。"""
    out = {
        "ok": True,
        "empty": bool(d.get("empty")),
        "fetched_at": d.get("fetched_at") or "",
        "source": d.get("source") or "trending",
        "proxy": d.get("proxy") or "",
        "errors": list(d.get("errors") or []),
        "translate_quota_out": bool(d.get("translate_quota_out")),
        "message": d.get("message") or "",
    }
    for key in _BOARD_KEYS:
        out[key] = d.get(key) or []
    for key in ("daily_note", "weekly_note", "monthly_note"):
        out[key] = d.get(key) or ""
    return out


def _board_message(d: dict, prefix: str = "抓好了") -> str:
    """GitHub 页自己的播报：只说三榜，别把热搜条数也念一遍。"""
    how = "官方 trending 榜" if d.get("source") == "trending" else "GitHub 接口兜底（口径是最近新建）"
    msg = (f"{prefix}：日 {len(d.get('daily') or [])}"
           f" · 周 {len(d.get('weekly') or [])}"
           f" · 月 {len(d.get('monthly') or [])}（{how}）")
    if d.get("translate_quota_out"):
        msg += "；中文翻译额度今天用完了，先看英文，明天自动恢复"
    return msg


def load(cfg: dict | None = None, payload: dict | None = None) -> dict:
    """读缓存。没有缓存时给空壳，不联网。"""
    d = tech.load(cfg, payload)
    out = _slice(d)
    if not out["empty"]:
        out["message"] = _board_message(d, "上次结果")
    return out


def refresh(cfg: dict | None = None, payload: dict | None = None) -> dict:
    """委托科技模块跑一次全量抓取，再把三榜切出来。

    科技模块有 90 秒连点保护，这里会原样把「刚抓过，N 秒后再点」透出来。
    """
    d = tech.refresh(cfg, payload)
    out = _slice(d)
    raw = d.get("message") or ""
    # 连点保护 / 抓取失败时不改写播报，原话更准确
    if "秒后再点" in raw or not d.get("ok"):
        out["message"] = raw
    else:
        out["message"] = _board_message(d)
    return out


MODULE = {
    "name": "github",
    "title": "GitHub 热门",
    "desc": "官方 Trending 日 / 周 / 月涨星榜，中英文简介对照；点开才联网",
    "default_time": "手动",
    "api": {"feed": load, "refresh": refresh},
}
