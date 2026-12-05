"""日记模块：四段式表单提交 → 本地落盘 → 追加到腾讯文档末尾。

数据目录：data/diary/inbox（待同步）、data/diary/synced（已同步），与其它模块互不共享。
"""
from __future__ import annotations

from datetime import date, datetime

from core import storage
from core.config import module_cfg

from . import sync_tencent as td

WEEKDAYS = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]


def _date_text(raw: str) -> str:
    """'2026-12-05' → '2026年12月5日星期六'（与用户原档格式一致）。"""
    d = datetime.strptime(raw, "%Y-%m-%d").date() if raw else date.today()
    return f"{d.year}年{d.month}月{d.day}日{WEEKDAYS[d.weekday()]}"


def _sections(cfg: dict) -> list[str]:
    return list(module_cfg(cfg, "diary").get("sections") or ["工作", "运动", "小红书", "闲鱼"])


def _target(cfg: dict) -> tuple[str, str]:
    mc = module_cfg(cfg, "diary")
    return mc.get("file_id", ""), mc.get("doc_url", "")


# ---------------- 动作 ----------------
def handle_submit(cfg: dict, payload: dict) -> dict:
    raw_date = (payload.get("date") or "").strip()
    try:
        date_line = _date_text(raw_date)
    except ValueError:
        raise ValueError("日期格式应为 YYYY-MM-DD")

    body = payload.get("sections") or {}
    if not isinstance(body, dict):
        raise ValueError("sections 必须是对象")
    filled = {k: (str(v).strip() if v is not None else "") for k, v in body.items()}
    if not any(filled.values()):
        raise ValueError("四个段落都是空的，先写点什么")

    file_id, doc_url = _target(cfg)
    record = {
        "date": raw_date or date.today().isoformat(),
        "date_text": date_line,
        "sections": filled,
        "status": "pending",
        "target_file_id": file_id,
        "target_doc_url": doc_url,
    }
    path = storage.write_record("diary", record)
    rec_id = record["id"]

    result = {"id": rec_id, "saved": str(path.relative_to(path.parents[2])), "synced": False}
    # 提交即尝试写回；失败不丢数据，留在待同步队列
    try:
        info = td.append_entry(cfg, file_id, date_line,
                               [(k, filled.get(k, "")) for k in _sections(cfg)])
        storage.mark_record("diary", rec_id, status="synced", synced_at=datetime.now().isoformat(timespec="seconds"))
        storage.move_record("diary", rec_id, storage.INBOX, storage.SYNCED)
        result.update(synced=True, append=info, message="已追加到腾讯文档末尾")
    except Exception as exc:
        storage.mark_record("diary", rec_id, status="pending", last_error=str(exc)[:300])
        result.update(synced=False, error_hint=str(exc)[:300],
                      message="已存本地，暂未写入文档（留在待同步队列）")
    return result


def handle_sync(cfg: dict, payload: dict) -> dict:
    file_id, _ = _target(cfg)
    ids = payload.get("ids")
    pending = storage.list_records("diary", storage.INBOX)
    if ids:
        pending = [r for r in pending if r.get("id") in set(ids)]

    done, failed = [], []
    for rec in sorted(pending, key=lambda r: r.get("date", "")):
        try:
            info = td.append_entry(cfg, file_id, rec["date_text"],
                                   [(k, rec["sections"].get(k, "")) for k in _sections(cfg)])
            storage.mark_record("diary", rec["id"], status="synced",
                                synced_at=datetime.now().isoformat(timespec="seconds"))
            storage.move_record("diary", rec["id"], storage.INBOX, storage.SYNCED)
            done.append({"id": rec["id"], "date": rec["date_text"], "append": info})
        except Exception as exc:
            storage.mark_record("diary", rec["id"], last_error=str(exc)[:300])
            failed.append({"id": rec["id"], "date": rec.get("date_text"), "error": str(exc)[:300]})
            break  # 连续失败通常是凭据问题，停下别硬刷
    return {"synced": done, "failed": failed,
            "message": f"同步成功 {len(done)} 条，失败 {len(failed)} 条"}


def build_reminder(cfg: dict) -> dict:
    mc = module_cfg(cfg, "diary")
    pending = len(storage.list_records("diary", storage.INBOX))
    tail = f"，另有 {pending} 条在待同步队列" if pending else ""
    return {
        "text": f"今天该写日记了——四段写完提交，直接进文档末尾{tail}",
        "href": mc.get("doc_url", ""),
    }


MODULE = {
    "name": "diary",
    "title": "日记",
    "desc": "四段式日记，提交后追加到腾讯文档末尾",
    "default_time": "21:00",
    "api": {"submit": handle_submit, "sync": handle_sync},
    "reminder": build_reminder,
}
