"""日记统计：把腾讯文档全文解析成「每天一条」，算连续天数与本周汇总。

为什么必须读线上：本地 synced/ 只从今天起有数据，2026-09-22 之前的历史全在文档里。
但线上读一次要 16 秒，所以优先吃最新一份 auto-*.txt 快照（每天备份时自动更新），
页面读缓存 0.1 秒；要立刻同步才联网刷新。

不猜、不编：解析不出来的段落一律跳过，只统计能认出来的部分。
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from pathlib import Path

from core import storage

from . import backup
from . import sync_openapi as oa

DATA = Path(__file__).resolve().parents[2] / "data" / "diary"
CACHE = DATA / "stats-cache.json"
# 解析逻辑一改就让旧缓存作废，免得多天之后还在读老格式的统计
CACHE_VERSION = 4

# 文档里的日期标题有两种写法（历史实测）：'2025年6月23日星期一' 与 '2026年9月19日 星期六'
DATE_RE = re.compile(r"^\s*(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日")

# 段标题关键词：老档写「实时客观记录 / 后续行动-代办启发」，新档写「客观事实记录 / 待办启发」，都得认
LABELS = ((re.compile(r"客观"), "facts"),
          (re.compile(r"情绪|心情|感受"), "mood"),
          (re.compile(r"观察|细节"), "observe"),
          (re.compile(r"思考|反思"), "think"),
          (re.compile(r"后续|待办|代办|行动"), "action"))

# 条目行：'工作： 看文档。' / '\t学习：\t'
ITEM_RE = re.compile(r"^\s*([^\s：:]{1,8})\s*[：:]\s*(.*)$")

# 这些是用户把空栏目写成标点的占位，统计时一律当没写
EMPTY_VALUES = {"", "。", ".", "，", ",", "、", "；", ";", "无", "-", "—"}


def _clean(value: str) -> str:
    v = (value or "").strip()
    return "" if v in EMPTY_VALUES else v


def _cache_dir() -> Path:
    DATA.mkdir(parents=True, exist_ok=True)
    return DATA


def _label_of(text: str) -> str | None:
    """是段标题就返回块名，不是就 None。只认关键词，避免把正文里的冒号句误当标题。"""
    t = text.strip().rstrip("：: \t")
    if not t or len(t) > 14:
        return None
    for pat, key in LABELS:
        if pat.search(t):
            return key
    return None


def parse_days(lines: list[str]) -> list[dict]:
    """把全文按日期切成每天一条，并抽出四块内容。无法识别的行不进统计。"""
    heads: list[tuple[int, str]] = []
    for i, line in enumerate(lines):
        m = DATE_RE.match(line)
        if m:
            y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
            try:
                heads.append((i, date(y, mo, d).isoformat()))
            except ValueError:
                continue
    if not heads:
        return []

    days: list[dict] = []
    for idx, (start, iso) in enumerate(heads):
        end = heads[idx + 1][0] if idx + 1 < len(heads) else len(lines)
        body = lines[start + 1:end]
        blocks = {"facts": [], "mood": "", "observe": "", "think": "", "action": ""}
        current: str | None = None
        for raw in body:
            s = raw.strip()
            if not s:
                continue
            key = _label_of(s)
            if key:
                current = key
                continue
            if current == "facts":
                m = ITEM_RE.match(raw)
                if m:
                    blocks["facts"].append({"name": m.group(1), "value": m.group(2).strip()})
                else:
                    blocks["facts"].append({"name": "", "value": s})
            elif current:
                blocks[current] = (blocks[current] + " " + s).strip() if blocks[current] else s
            # current 为空（日期后第一行不是标题）：丢弃，不猜归属
        days.append({"date": iso, "title": lines[start].strip(), "blocks": blocks})
    return days


def _from_snapshot() -> tuple[list[dict], str]:
    """读最新一份线上快照，0.1 秒，不联网。"""
    snaps = sorted(backup._dir().glob(f"{backup.ONLINE_PREFIX}*.txt"),
                   key=lambda p: p.stat().st_mtime, reverse=True)
    if not snaps:
        return [], ""
    text = snaps[0].read_text(encoding="utf-8")
    return parse_days(text.split("\n")), snaps[0].name


def _from_online(cfg: dict) -> tuple[list[dict], str]:
    """联网读线上全文（约 16 秒）。快照过期或用户点刷新时用。"""
    return parse_days(oa.read_paragraphs(cfg)), "online"


def _merge_local(days: list[dict]) -> list[dict]:
    """把本地记录并进来：今天刚写、快照还没更新时，页面也能立刻看到。"""
    rows = storage.list_records("diary", storage.SYNCED) + storage.list_records("diary", storage.INBOX)
    if not rows:
        return days
    by_date = {d["date"]: d for d in days}
    for rec in rows:
        iso = rec.get("date") or ""
        if not iso:
            continue
        item = by_date.get(iso)
        if item is None:
            item = {"date": iso, "title": rec.get("date_text") or iso,
                    "blocks": {"facts": [], "mood": "", "observe": "", "think": "", "action": ""}}
            days.append(item)
            by_date[iso] = item
        have = {(f.get("name"), f.get("value")) for f in item["blocks"]["facts"]}
        for name, value in (rec.get("items") or {}).items():
            if value and (name, value) not in have:
                item["blocks"]["facts"].append({"name": name, "value": value})
        for name, value in (rec.get("reflections") or {}).items():
            key = _label_of(name)
            if key and key != "facts" and value:
                item["blocks"][key] = (item["blocks"][key] + " " + value).strip() \
                    if item["blocks"][key] else value
    days.sort(key=lambda d: d["date"])
    return days


def _merge_same_day(days: list[dict]) -> list[dict]:
    """同一天写了多篇的合并成一条（实测 2026-09-22 有两篇）。

    条目按名称归并：同名的内容用「；」接起来，而不是并排出现两个「工作：」。
    「。」这种空占位一律丢掉。
    """
    out: dict[str, dict] = {}
    for d in days:
        cur = out.get(d["date"])
        if cur is None:
            facts = [{"name": f.get("name") or "", "value": _clean(f.get("value"))}
                     for f in d["blocks"]["facts"]]
            out[d["date"]] = {"date": d["date"], "title": d["title"],
                              "blocks": {"facts": [f for f in facts if f["value"]],
                                         "mood": _clean(d["blocks"].get("mood")),
                                         "observe": _clean(d["blocks"].get("observe")),
                                         "think": _clean(d["blocks"].get("think")),
                                         "action": _clean(d["blocks"].get("action"))}}
            continue
        index = {(f.get("name") or ""): f for f in cur["blocks"]["facts"]}
        for f in d["blocks"]["facts"]:
            name, value = f.get("name") or "", _clean(f.get("value"))
            if not value:
                continue
            hit = index.get(name)
            if hit is None:
                item = {"name": name, "value": value}
                cur["blocks"]["facts"].append(item)
                index[name] = item
            elif value not in (hit.get("value") or ""):
                prev = hit.get("value") or ""
                # 前一句已经有句号收尾就不再补分号，免得出现「。；」
                hit["value"] = value if not prev else (f"{prev}{value}" if prev.endswith("。") else f"{prev}；{value}")
        for key in ("mood", "observe", "think", "action"):
            val = _clean(d["blocks"].get(key))
            if val and val not in (cur["blocks"][key] or ""):
                cur["blocks"][key] = f"{cur['blocks'][key]} {val}".strip() if cur["blocks"][key] else val
    return [out[k] for k in sorted(out)]


def refresh(cfg: dict, force: bool = False) -> dict:
    """生成/更新缓存。force=True 才联网；否则吃快照。"""
    source, src_name = "snapshot", ""
    days: list[dict] = []
    if not force:
        days, src_name = _from_snapshot()
    error = ""
    if force or not days:
        try:
            days, src_name = _from_online(cfg)
            source = "online"
        except Exception as exc:  # noqa: BLE001
            error = oa.humanize(exc)
            if not days:
                days, src_name = _from_snapshot()
                source = "snapshot"
    days = _merge_local(_merge_same_day(days))
    payload = {"v": CACHE_VERSION,
               "built_at": datetime.now().isoformat(timespec="seconds"),
               "source": source, "src_name": src_name, "error": error,
               "total_days": len(days), "days": days}
    _cache_dir()
    CACHE.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return payload


def load(cfg: dict) -> dict:
    """读缓存；没有或超过 12 小时就重建（重建优先快照，不联网）。"""
    if CACHE.exists():
        try:
            data = json.loads(CACHE.read_text(encoding="utf-8"))
            built = datetime.fromisoformat(data.get("built_at") or "2000-01-01")
            fresh = (datetime.now() - built).total_seconds() < 12 * 3600
            if fresh and data.get("v") == CACHE_VERSION:
                return data
        except (OSError, ValueError):
            pass
    return refresh(cfg)


def dates_of(data: dict) -> set[str]:
    return {d["date"] for d in (data.get("days") or [])}


def streak(dates: set[str], today: date) -> dict:
    """连续天数（宽容算法，用户 2026-12-06 选定）。

    今天写了就从今天数；今天没写但昨天写了，仍算连续——给一整天时间，到 24 点才断。
    """
    today_done = today.isoformat() in dates
    anchor = today if today_done else today - timedelta(days=1)
    current, cursor = 0, anchor
    while cursor.isoformat() in dates:
        current += 1
        cursor -= timedelta(days=1)

    best, run, prev = 0, 0, None
    for iso in sorted(dates):
        try:
            d = date.fromisoformat(iso)
        except ValueError:
            continue
        run = run + 1 if (prev and (d - prev).days == 1) else 1
        best = max(best, run)
        prev = d

    last = max(dates) if dates else ""
    gap = (today - date.fromisoformat(last)).days if last else None
    return {"current": current, "best": best, "today_done": today_done,
            "last_date": last, "gap_days": gap, "total_days": len(dates)}


def summary(cfg: dict) -> dict:
    """给首页那格「连续天数」用。"""
    data = load(cfg)
    dates = dates_of(data)
    st = streak(dates, date.today())
    st.update(built_at=data.get("built_at"), source=data.get("source"),
              src_name=data.get("src_name"), error=data.get("error") or "",
              total_scanned=data.get("total_days") or 0)
    if not st["today_done"] and st["current"]:
        st["hint"] = f"今天还没写，写完全连上（已连续 {st['current']} 天）"
    elif st["today_done"]:
        st["hint"] = f"已连续 {st['current']} 天，今天这篇已进文档"
    elif st["gap_days"] is not None:
        st["hint"] = f"上次记录在 {st['last_date']}（{st['gap_days']} 天前）"
    else:
        st["hint"] = "还没有记录，今天写下第一条"
    return st


def week_days(data: dict, start: date, end: date) -> list[dict]:
    return [d for d in (data.get("days") or []) if start.isoformat() <= d["date"] <= end.isoformat()]
