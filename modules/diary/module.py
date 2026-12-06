"""日记模块：五段式表单提交 → 本地落盘 → 按原档格式追加到腾讯文档末尾。

段落格式照用户现有文档还原（2026-12-05 核对，字体统一宋体）：
    2026年9月22日 星期二          Heading1 / 加粗 18pt 宋体
    客观事实记录：\t               加粗 宋体 10.5
    工作：\t xxx                   加粗 宋体 10.5（标签与内容以 Tab 分隔）
    （学习条目带制表符缩进）
    空行
    情绪感受：                     加粗标签
    \\t正文                        制表符缩进、不加粗 宋体 10.5
    观察与细节捕捉：/ 思考与反思：/ 后续行动/代办启发： 同上

数据目录：data/diary/inbox（待同步）、data/diary/synced（已同步），与其它模块互不共享。
"""
from __future__ import annotations

from datetime import date, datetime

from core import storage
from core.config import module_cfg

from . import sync_tencent as td

WEEKDAYS = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]

TITLE_FMT = {"bold": True, "font_size": 18, "font_family": "宋体"}
LABEL_FMT = {"bold": True, "font_size": 10.5, "font_family": "宋体"}
BODY_FMT = {"font_size": 10.5, "font_family": "宋体"}
BLANK = ""  # 空段落：接口对空文本的解释是「在此处插段落分隔」，文档末尾即得到真正的空行


def _date_text(raw: str) -> str:
    """'2026-12-05' → '2026年12月5日 星期六'（与原档一致：日期与星期之间一个空格）。"""
    d = datetime.strptime(raw, "%Y-%m-%d").date() if raw else date.today()
    return f"{d.year}年{d.month}月{d.day}日 {WEEKDAYS[d.weekday()]}"


def _layout(cfg: dict) -> dict:
    mc = module_cfg(cfg, "diary")
    return {
        "record_label": mc.get("record_label") or "客观事实记录：",
        "items": list(mc.get("record_items") or [{"name": "工作"}, {"name": "运动"},
                                                 {"name": "看书"},
                                                 {"name": "学习", "indent": True}]),
        "reflections": list(mc.get("reflections") or ["情绪感受", "观察与细节捕捉",
                                                      "思考与反思", "后续行动/代办启发"]),
    }


def _item_names(cfg: dict) -> list[dict]:
    return _layout(cfg)["items"]


def _reflection_names(cfg: dict) -> list[str]:
    return _layout(cfg)["reflections"]


def _target(cfg: dict) -> tuple[str, str]:
    mc = module_cfg(cfg, "diary")
    return mc.get("file_id", ""), mc.get("doc_url", "")


def build_blocks(cfg: dict, date_line: str, items: dict, reflections: dict) -> list[dict]:
    """把一条日记摊成文档里应有的段落序列。"""
    layout = _layout(cfg)
    blocks: list[dict] = [{"text": date_line, "level": "1", "fmt": TITLE_FMT}]
    blocks.append({"text": layout["record_label"] + "\t", "level": "0", "fmt": LABEL_FMT})

    for spec in layout["items"]:
        name = spec["name"] if isinstance(spec, dict) else str(spec)
        prefix = "\t" if isinstance(spec, dict) and spec.get("indent") else ""
        content = (items.get(name) or "").strip()
        blocks.append({"text": f"{prefix}{name}：\t{content}".rstrip() if content
                       else f"{prefix}{name}：\t", "level": "0", "fmt": LABEL_FMT})

    blocks.append({"text": BLANK, "level": "0"})  # 条目与情绪感受之间的空行

    for name in layout["reflections"]:
        blocks.append({"text": f"{name}：", "level": "0", "fmt": LABEL_FMT})
        body = (reflections.get(name) or "").strip()
        blocks.append({"text": "\t" + body if body else "\t", "level": "0", "fmt": BODY_FMT})

    blocks.append({"text": BLANK, "level": "0"})  # 与下一篇之间的空行
    return blocks


# ---------------- 动作 ----------------
def handle_submit(cfg: dict, payload: dict) -> dict:
    raw_date = (payload.get("date") or "").strip()
    try:
        date_line = _date_text(raw_date)
    except ValueError:
        raise ValueError("日期格式应为 YYYY-MM-DD")

    items = payload.get("items") or {}
    reflections = payload.get("reflections") or {}
    if not isinstance(items, dict) or not isinstance(reflections, dict):
        raise ValueError("items / reflections 必须是对象")
    items = {k: (str(v).strip() if v is not None else "") for k, v in items.items()}
    reflections = {k: (str(v).strip() if v is not None else "") for k, v in reflections.items()}
    if not any(items.values()) and not any(reflections.values()):
        raise ValueError("全部为空，先写点什么")

    file_id, doc_url = _target(cfg)
    record = {
        "date": raw_date or date.today().isoformat(),
        "date_text": date_line,
        "items": items,
        "reflections": reflections,
        "status": "pending",
        "target_file_id": file_id,
        "target_doc_url": doc_url,
    }
    path = storage.write_record("diary", record)
    rec_id = record["id"]

    result = {"id": rec_id, "saved": f"data/diary/inbox/{rec_id}.json", "synced": False}
    try:
        blocks = build_blocks(cfg, date_line, items, reflections)
        info = td.append_entry(cfg, file_id, blocks, body_fmt=BODY_FMT)
        storage.mark_record("diary", rec_id, status="synced",
                            synced_at=datetime.now().isoformat(timespec="seconds"))
        storage.move_record("diary", rec_id, storage.INBOX, storage.SYNCED)
        result.update(synced=True, append={"date": date_line, "paragraphs": len(info["paragraphs"])},
                      message="已追加到腾讯文档末尾")
    except Exception as exc:
        hint = td.humanize(exc)
        storage.mark_record("diary", rec_id, status="pending", last_error=hint)
        result.update(synced=False, error_hint=hint,
                      message=hint,
                      saved_hint="内容已安全存本地（待同步队列），不会丢")
    return result


def _preview(rec: dict, limit: int = 70) -> str:
    """把一条记录压成一行摘要，用于页面回看。"""
    parts: list[str] = []
    for name, body in (rec.get("items") or {}).items():
        if body:
            parts.append(f"{name}：{body}")
    for name, body in (rec.get("reflections") or {}).items():
        if body:
            parts.append(f"{name}：{body}")
    text = " / ".join(parts)
    return text[:limit] + ("…" if len(text) > limit else "")


def list_records(cfg: dict, payload: dict) -> dict:
    """本地回看：已同步 + 待同步合并，按日期倒序。只读本地，不请求文档。"""
    rows = storage.list_records("diary", storage.SYNCED) + storage.list_records("diary", storage.INBOX)
    rows.sort(key=lambda r: (r.get("date", ""), r.get("created_at", "")), reverse=True)
    return {
        "records": [{"id": r.get("id"), "date": r.get("date"), "date_text": r.get("date_text"),
                     "status": r.get("status", "pending"), "preview": _preview(r)}
                    for r in rows[:30]],
        "total": len(rows),
    }


def handle_sync(cfg: dict, payload: dict) -> dict:
    file_id, _ = _target(cfg)
    ids = payload.get("ids")
    pending = storage.list_records("diary", storage.INBOX)
    if ids:
        pending = [r for r in pending if r.get("id") in set(ids)]

    done, failed = [], []
    for rec in sorted(pending, key=lambda r: r.get("date", "")):
        try:
            blocks = build_blocks(cfg, rec["date_text"], rec.get("items") or {},
                                  rec.get("reflections") or {})
            td.append_entry(cfg, file_id, blocks, body_fmt=BODY_FMT)
            storage.mark_record("diary", rec["id"], status="synced",
                                synced_at=datetime.now().isoformat(timespec="seconds"))
            storage.move_record("diary", rec["id"], storage.INBOX, storage.SYNCED)
            done.append({"id": rec["id"], "date": rec["date_text"]})
        except Exception as exc:
            hint = td.humanize(exc)
            storage.mark_record("diary", rec["id"], last_error=hint)
            failed.append({"id": rec["id"], "date": rec.get("date_text"), "error": hint})
            break  # 连续失败通常是凭据问题，停下别硬刷
    msg = f"同步成功 {len(done)} 条，失败 {len(failed)} 条"
    if done:
        td.record_success()
    if failed:
        msg = f"没能同步：{failed[0]['error']}"
    return {"synced": done, "failed": failed, "message": msg}


def capability(cfg: dict, payload: dict) -> dict:
    """本进程现在能不能写腾讯文档；不能就明说原因，别让人对着报错猜。"""
    info = td.probe(cfg)
    pending = len(storage.list_records("diary", storage.INBOX))
    meta = td.cred_meta()
    info.update(pending=pending, cred_exported_at=meta.get("exported_at"),
                last_ok=meta.get("last_ok"))
    if info["can_write"]:
        info["note"] = ""
    else:
        note = "现在提交仍会保存到本地待同步队列，等管家在会话里执行一次同步就会写进文档。"
        exported = meta.get("exported_at")
        if exported and info.get("reason") in ("no_token", "no_reply", "sandbox", "other"):
            note = (f"本地凭据导出于 {exported}，现在多半已失效——"
                    f"让管家刷新一次凭据（save-cred）即可恢复。{note}")
        info["note"] = note
    return info


def build_reminder(cfg: dict) -> dict:
    mc = module_cfg(cfg, "diary")
    today = date.today().isoformat()
    synced = storage.list_records("diary", storage.SYNCED)
    inbox = storage.list_records("diary", storage.INBOX)
    all_rows = synced + inbox

    todays = [r for r in all_rows if r.get("date") == today]
    pending = len(inbox)
    tail = f"，另有 {pending} 条在待同步队列" if pending else ""

    if todays:
        return {"text": f"今天的日记已经写了 {len(todays)} 条{tail}",
                "href": mc.get("doc_url", "")}

    last = max((r.get("date", "") for r in all_rows), default="")
    if last:
        return {"text": f"今天还没写日记，上一篇是 {last} 那天的{tail}",
                "href": mc.get("doc_url", "")}
    return {"text": f"今天该写日记了——五段写完提交，直接进文档末尾{tail}",
            "href": mc.get("doc_url", "")}


MODULE = {
    "name": "diary",
    "title": "日记",
    "desc": "五段式日记，提交后按原档格式追加到腾讯文档末尾",
    "default_time": "21:00",
    "api": {"submit": handle_submit, "sync": handle_sync, "records": list_records,
            "capability": capability},
    "reminder": build_reminder,
}
