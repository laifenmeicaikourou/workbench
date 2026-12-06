"""周回顾：把一周的日记摘成一篇，存本地 Markdown，并按日记同级格式写回腾讯文档末尾。

三条硬规矩（2026-12-06 用户确认）：
1. 只追加，不改已有段落；写入前走同一个备份钩子；
2. 同一周只写一次——文档里已有「第 N 周回顾」就跳过，要重写必须 --force；
3. 全是原文摘录 + 计数，不改写、不总结、不补话。

渲染成 Markdown 是给人看的完整版；写进文档的是压缩版（每天一行），免得把文档撑得太长。
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from pathlib import Path

from . import backup
from . import stats
from . import sync_openapi as oa
from . import sync_tencent as td

DATA = Path(__file__).resolve().parents[2] / "data" / "diary"
REVIEWS = DATA / "reviews"

# 与 module.py 的三个常量同值（那边供日记用，这里为避开循环导入单独定义）
TITLE_FMT = {"bold": True, "font_size": 15, "font_family": "宋体"}
LABEL_FMT = {"bold": True, "font_size": 14, "font_family": "宋体"}
BODY_FMT = {"font_size": 12, "font_family": "宋体"}
BLANK = ""

WEEKDAYS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
BLOCK_TITLE = (("facts", "事实"), ("mood", "情绪"), ("observe", "观察与细节"),
               ("think", "思考与反思"), ("action", "后续行动"))


def week_key(day: date) -> str:
    iso = day.isocalendar()
    return f"{iso[0]}-W{iso[1]:02d}"


def week_bounds(day: date) -> tuple[date, date]:
    start = day - timedelta(days=day.weekday())
    return start, start + timedelta(days=6)


def _dir() -> Path:
    REVIEWS.mkdir(parents=True, exist_ok=True)
    return REVIEWS


def done_path(key: str) -> Path:
    return _dir() / f"{key}.json"


def is_done(key: str) -> bool:
    return done_path(key).exists()


def _counts(days: list[dict]) -> dict:
    """统计本周写了几天、各条目各占几天。只数「有内容」的条，空的不算。"""
    item_days: dict[str, int] = {}
    for d in days:
        hit = set()
        for f in d["blocks"]["facts"]:
            name, value = f.get("name") or "", stats._clean(f.get("value"))
            if name and value:
                hit.add(name)
        for name in hit:
            item_days[name] = item_days.get(name, 0) + 1
    top = sorted(item_days.items(), key=lambda kv: (-kv[1], kv[0]))[:6]
    return {"written": len(days), "items": top}


def _fmt_day(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{d.month:02d}-{d.day:02d} {WEEKDAYS[d.weekday()]}"


def _facts_line(d: dict, limit: int = 110) -> str:
    parts = []
    for f in d["blocks"]["facts"]:
        name, value = f.get("name") or "", stats._clean(f.get("value"))
        if name and value:
            parts.append(f"{name}：{value}")
    text = ""
    for p in parts:
        text = p if not text else (f"{text}{p}" if text.endswith("。") else f"{text}；{p}")
    return text if len(text) <= limit else text[:limit - 1] + "…"


def render_markdown(key: str, start: date, end: date, days: list[dict]) -> str:
    cnt = _counts(days)
    head = f"{start.month:02d}-{start.day:02d} ~ {end.month:02d}-{end.day:02d}"
    out = [f"# {start.year} 年第 {int(key.split('-W')[1])} 周回顾（{head}）", ""]
    bits = [f"本周写了 {cnt['written']} 天 / 共 7 天"]
    bits += [f"{name} {n} 天" for name, n in cnt["items"]]
    out += [" · ".join(bits), ""]

    by_date = {d["date"]: d for d in days}
    for block, title in BLOCK_TITLE:
        out.append(f"## {title}")
        if block == "facts":
            before = len(out)
            for iso in sorted(by_date):
                line = _facts_line(by_date[iso])
                if line:
                    out.append(f"### {_fmt_day(iso)}")
                    for f in by_date[iso]["blocks"]["facts"]:
                        name, value = f.get("name") or "", stats._clean(f.get("value"))
                        if name and value:
                            out.append(f"- {name}：{value}")
                    out.append("")
            if len(out) == before:
                out.append("- （这周没写）")
            elif out and out[-1] == "":
                out.pop()
        else:
            rows = [(iso, stats._clean(by_date[iso]["blocks"][block])) for iso in sorted(by_date)
                    if stats._clean(by_date[iso]["blocks"][block])]
            for iso, text in rows:
                out.append(f"- {_fmt_day(iso)}：{text}")
            if not rows:
                out.append("- （这周没写）")
        out.append("")
    return "\n".join(out).rstrip() + "\n"


def build_blocks(start: date, end: date, days: list[dict], key: str) -> list[dict]:
    """写回文档的压缩版：每天一行，跟日记同级格式。"""
    cnt = _counts(days)
    title = f"{start.year}年第{int(key.split('-W')[1])}周回顾（{start.month}月{start.day}日—{end.month}月{end.day}日）"
    bits = [f"本周写了 {cnt['written']} 天"]
    bits += [f"{name} {n} 天" for name, n in cnt["items"]]
    blocks: list[dict] = [{"text": title, "level": "1", "fmt": TITLE_FMT},
                          {"text": " · ".join(bits), "level": "0", "fmt": BODY_FMT}]
    by_date = {d["date"]: d for d in days}
    for block, name in BLOCK_TITLE:
        blocks.append({"text": f"{name}：", "level": "0", "fmt": LABEL_FMT})
        if block == "facts":
            wrote = False
            for iso in sorted(by_date):
                line = _facts_line(by_date[iso])
                if line:
                    blocks.append({"text": f"\t{_fmt_day(iso)} {line}", "level": "0", "fmt": BODY_FMT})
                    wrote = True
            if not wrote:
                blocks.append({"text": "\t（这周没写）", "level": "0", "fmt": BODY_FMT})
        else:
            rows = [(iso, stats._clean(by_date[iso]["blocks"][block])) for iso in sorted(by_date)
                    if stats._clean(by_date[iso]["blocks"][block])]
            for iso, text in rows:
                blocks.append({"text": f"\t{_fmt_day(iso)}：{text}", "level": "0", "fmt": BODY_FMT})
            if not rows:
                blocks.append({"text": "\t（这周没写）", "level": "0", "fmt": BODY_FMT})
    blocks.append({"text": BLANK, "level": "0"})
    return blocks


def _already_in_doc(start: date, key: str) -> bool:
    """文档里是否已有这一周的回顾（读最新快照，不联网）。"""
    try:
        snaps = sorted((DATA / "backup").glob("auto-*.txt"), key=lambda p: p.stat().st_mtime, reverse=True)
        if not snaps:
            return False
        text = snaps[0].read_text(encoding="utf-8")
    except OSError:
        return False
    week = int(key.split("-W")[1])
    return bool(re.search(rf"{start.year}\s*年第\s*{week}\s*周回顾", text))


def generate(cfg: dict, day: date | None = None, force: bool = False,
             write_doc: bool = True) -> dict:
    """生成一周回顾。force 才允许重写已存在的那一周，也才允许重复写文档。"""
    day = day or date.today()
    start, end = week_bounds(day)
    key = week_key(day)

    if is_done(key) and not force:
        return {"ok": True, "skipped": True, "week": key,
                "message": f"{key} 的回顾已经生成过了，要重做加 --force"}

    data = stats.load(cfg)
    days = stats.week_days(data, start, end)
    md = render_markdown(key, start, end, days)
    md_path = _dir() / f"{key}.md"
    md_path.write_text(md, encoding="utf-8")

    result = {"ok": True, "skipped": False, "week": key,
              "start": start.isoformat(), "end": end.isoformat(),
              "days_written": len(days), "md": str(md_path),
              "counts": _counts(days), "doc": None, "doc_error": ""}

    if write_doc and days:
        if not force and _already_in_doc(start, key):
            result["doc"] = "skipped"
            result["doc_note"] = "文档里已经有这一周的回顾了，没重复写"
        else:
            file_id = (cfg.get("modules") or {}).get("diary", {}).get("file_id", "")
            blocks = build_blocks(start, end, days, key)
            # 改远端之前先留底，跟日记提交走同一个钩子；备份失败不拦写入
            result["backup"] = backup.ensure_daily(cfg).get("message", "")
            try:
                info = td.append_entry(cfg, file_id, blocks, body_fmt=BODY_FMT)
                result["doc"] = "written"
                result["doc_paragraphs"] = len(info.get("paragraphs") or blocks)
            except Exception as primary:  # noqa: BLE001
                primary_hint = td.humanize(primary)
                try:
                    oa.append_entry(cfg, blocks)
                    result["doc"] = "written"
                    result["doc_degraded"] = True
                    result["doc_note"] = f"主通道不通（{primary_hint}），已走备用通道写入：文字在，字体字号可能不一致"
                except Exception as backup_exc:  # noqa: BLE001
                    result["doc"] = "failed"
                    result["doc_error"] = f"{primary_hint}；备用通道也没成（{oa.humanize(backup_exc)}）"
    elif write_doc and not days:
        result["doc"] = "skipped"
        result["doc_note"] = "这周没有记录，没往文档里写空回顾"

    if result["days_written"]:
        # 空周不留完成标记：这样后面哪天补写了，自动流程还会再生成一次
        done_path(key).write_text(json.dumps({
            "week": key, "generated_at": datetime.now().isoformat(timespec="seconds"),
            "days_written": result["days_written"], "doc": result["doc"],
            "md": str(md_path),
        }, ensure_ascii=False, indent=1), encoding="utf-8")

    msg = f"{key} 回顾已生成：写了 {result['days_written']} 天"
    if result["doc"] == "written":
        msg += "，已写进文档末尾"
    elif result["doc"] == "skipped":
        msg += f"（{result.get('doc_note', '没写文档')}）"
    elif result["doc"] == "failed":
        msg += f"，但写文档失败：{result['doc_error']}"
    result["message"] = msg
    return result


def due(now: datetime | None = None) -> str | None:
    """该不该自动跑：周日 21:30 之后跑本周；周一补跑上一周（周日没开机的情况）。"""
    now = now or datetime.now()
    today = now.date()
    if today.weekday() == 6 and (now.hour, now.minute) >= (21, 30):
        return week_key(today)
    if today.weekday() == 0:
        return week_key(today - timedelta(days=1))
    return None


def auto_run(cfg: dict) -> dict:
    """提醒或页面加载时调一次：到点且没生成就生成，绝不抛异常。"""
    try:
        key = due()
        if not key or is_done(key):
            return {"ok": True, "skipped": True, "week": key or ""}
        target_day = date.today()
        if date.today().weekday() == 0:
            target_day = date.today() - timedelta(days=1)
        return generate(cfg, target_day, force=False, write_doc=True)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "skipped": True, "message": f"周回顾没跑成（{type(exc).__name__}: {exc}）"}


def listing(limit: int = 12) -> list[dict]:
    rows = []
    for p in sorted(_dir().glob("*.md"), key=lambda x: x.stat().st_mtime, reverse=True)[:limit]:
        rows.append({"week": p.stem, "name": p.name,
                     "time": f"{datetime.fromtimestamp(p.stat().st_mtime):%Y-%m-%d %H:%M}"})
    return rows
