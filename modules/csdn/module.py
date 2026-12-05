"""CSDN 文章模块：只做提醒与登记。

边界（已确认）：CSDN 没有官方的「写文章 / 发布」接口，发布必须人工点按钮，
因此本模块不调用任何发布接口，只登记文章状态并在草稿堆积时提醒。
数据目录：data/csdn/records/
"""
from __future__ import annotations

from datetime import date

from core import storage
from core.config import module_cfg

BOX = "records"


def _statuses(cfg: dict) -> list[str]:
    return list(module_cfg(cfg, "csdn").get("statuses") or ["草稿", "已发布"])


def _records() -> list[dict]:
    return storage.list_records("csdn", BOX)


def list_records(cfg: dict, payload: dict) -> dict:
    rows = sorted(_records(), key=lambda r: (r.get("date", ""), r.get("created_at", "")), reverse=True)
    drafts = [r for r in rows if r.get("status") == "草稿"]
    return {"records": rows, "draft_count": len(drafts),
            "published_count": len(rows) - len(drafts), "statuses": _statuses(cfg)}


def add_record(cfg: dict, payload: dict) -> dict:
    title = (payload.get("title") or "").strip()
    if not title:
        raise ValueError("文章标题不能为空")
    status = (payload.get("status") or "草稿").strip()
    if status not in _statuses(cfg):
        raise ValueError(f"状态只能是 {' / '.join(_statuses(cfg))}")

    raw_date = (payload.get("date") or "").strip() or date.today().isoformat()
    record = {"title": title, "status": status, "url": (payload.get("url") or "").strip(),
              "note": (payload.get("note") or "").strip(), "date": raw_date}
    storage.write_record("csdn", record, BOX)
    return {"id": record["id"], "message": f"已登记：{title}（{status}）"}


def mark_status(cfg: dict, payload: dict) -> dict:
    rec_id = (payload.get("id") or "").strip()
    status = (payload.get("status") or "").strip()
    if not rec_id or status not in _statuses(cfg):
        raise ValueError("缺少 id 或状态不合法")
    updated = storage.update_record("csdn", rec_id, BOX, status=status)
    if updated is None:
        raise ValueError("没有这条记录")
    return {"message": f"已标记为{status}：{updated.get('title', '')}"}


def build_reminder(cfg: dict) -> dict:
    rows = _records()
    drafts = [r for r in rows if r.get("status") == "草稿"]
    if not rows:
        return {"text": "还没登记任何文章——把草稿箱的标题记一条", "href": "/modules/csdn/"}
    if drafts:
        names = "、".join(r.get("title", "")[:12] for r in drafts[:3])
        more = "…" if len(drafts) > 3 else ""
        return {"text": f"草稿箱有 {len(drafts)} 篇没发：{names}{more}", "href": "/modules/csdn/"}
    return {"text": "登记的草稿都发完了，可以写新的", "href": "/modules/csdn/"}


MODULE = {
    "name": "csdn",
    "title": "CSDN 文章",
    "desc": "提醒发布草稿箱文章；无发布接口，只做登记与提醒",
    "default_time": "09:00",
    "api": {"records": list_records, "add": add_record, "mark": mark_status},
    "reminder": build_reminder,
}
