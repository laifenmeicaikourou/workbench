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

from . import backup
from . import review as review_mod
from . import stats as stats_mod
from . import sync_openapi as oa
from . import sync_tencent as td

WEEKDAYS = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]

TITLE_FMT = {"bold": True, "font_size": 15, "font_family": "宋体"}    # 小三
LABEL_FMT = {"bold": True, "font_size": 14, "font_family": "宋体"}    # 四号
BODY_FMT = {"font_size": 12, "font_family": "宋体"}                   # 小四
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
        extra = "\t" if isinstance(spec, dict) and spec.get("indent") else ""
        content = (items.get(name) or "").strip()
        body = f" {content}" if content else ""
        # 行首统一缩进一格：条目是挂在「客观事实记录：」下面的，四行要齐平（和「学习」同列）；
        # 冒号后面只用一个空格，绝不用制表符或全角空格补齐——
        # 2026-12-06 用户按截图指出"是前面没有 tab 出来，后面的内容是空格"。
        # 条目行整行不加粗：加粗只留给四个段标题（客观事实记录/情绪感受/观察与细节捕捉/
        # 思考与反思/后续行动），标题下面的正文一律正文字体——2026-12-06 用户明确要求。
        blocks.append({"text": f"\t{extra}{name}：{body}", "level": "0", "fmt": BODY_FMT})

    blocks.append({"text": BLANK, "level": "0"})  # 条目与情绪感受之间的空行

    for name in layout["reflections"]:
        blocks.append({"text": f"{name}：", "level": "0", "fmt": LABEL_FMT})
        body = (reflections.get(name) or "").strip()
        blocks.append({"text": "\t" + body if body else "\t", "level": "0", "fmt": BODY_FMT})

    blocks.append({"text": BLANK, "level": "0"})  # 与下一篇之间的空行
    return blocks


# ---------------- 动作 ----------------


def _append_with_fallback(cfg: dict, file_id: str, blocks: list[dict]) -> dict:
    """先走格式完整的主通道，不通再走开放平台兜底（只保文字）。

    为什么要有兜底：主通道吃的是宿主会话凭据，凭据一失效就会哑掉；
    而开放平台那套用自己的三件套鉴权，不依赖会话。代价是设不了字体和字号，
    所以只在主通道失败时用——宁可格式差一点，也别让记录卡在本地。
    """
    # 改远端之前先留底：每天第一次写入前自动打一份线上全文 + 本地副本。
    # 这个钩子内部吞掉所有异常，备份失败绝不拦写入。
    snapshot = backup.ensure_daily(cfg)

    try:
        info = td.append_entry(cfg, file_id, blocks, body_fmt=BODY_FMT)
        info["channel"] = "mcp"
        info["backup"] = "" if snapshot.get("skipped") else snapshot.get("message", "")
        return info
    except Exception as primary:
        primary_hint = td.humanize(primary)
        try:
            info = oa.append_entry(cfg, blocks)
        except Exception as backup_exc:
            raise RuntimeError(f"{primary_hint}；备用通道也没成（{oa.humanize(backup_exc)}）") from backup_exc
        info["degraded"] = True
        info["primary_error"] = primary_hint
        info["backup"] = "" if snapshot.get("skipped") else snapshot.get("message", "")
        return info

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
        info = _append_with_fallback(cfg, file_id, blocks)
        storage.mark_record("diary", rec_id, status="synced",
                            synced_at=datetime.now().isoformat(timespec="seconds"),
                            channel=info.get("channel"),
                            degraded=bool(info.get("degraded")))
        storage.move_record("diary", rec_id, storage.INBOX, storage.SYNCED)
        if info.get("degraded"):
            msg = "已写入腾讯文档（走的备用通道：文字完整，字体字号可能和原档不一致）"
        else:
            msg = "已追加到腾讯文档末尾"
        result.update(synced=True, append={"date": date_line, "paragraphs": len(info["paragraphs"])},
                      channel=info.get("channel"), degraded=bool(info.get("degraded")),
                      backup=info.get("backup") or "",
                      message=msg)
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
            info = _append_with_fallback(cfg, file_id, blocks)
            storage.mark_record("diary", rec["id"], status="synced",
                                synced_at=datetime.now().isoformat(timespec="seconds"),
                                channel=info.get("channel"),
                                degraded=bool(info.get("degraded")))
            storage.move_record("diary", rec["id"], storage.INBOX, storage.SYNCED)
            done.append({"id": rec["id"], "date": rec["date_text"],
                         "channel": info.get("channel"), "degraded": bool(info.get("degraded"))})
        except Exception as exc:
            hint = td.humanize(exc)
            storage.mark_record("diary", rec["id"], last_error=hint)
            failed.append({"id": rec["id"], "date": rec.get("date_text"), "error": hint})
            break  # 连续失败通常是凭据问题，停下别硬刷
    degraded = [d for d in done if d.get("degraded")]
    msg = f"同步成功 {len(done)} 条，失败 {len(failed)} 条"
    if degraded:
        msg = f"同步 {len(done)} 条，其中 {len(degraded)} 条走的备用通道（文字在，字体字号可能不一致）"
    if done:
        td.record_success()
    if failed:
        msg = f"没能同步：{failed[0]['error']}"
    return {"synced": done, "failed": failed, "message": msg}


def capability(cfg: dict, payload: dict) -> dict:
    """本进程现在能不能写腾讯文档；不能就明说原因，别让人对着报错猜。"""
    info = td.probe(cfg)
    backup = oa.probe(cfg)
    pending = len(storage.list_records("diary", storage.INBOX))
    meta = td.cred_meta()
    info.update(pending=pending, cred_exported_at=meta.get("exported_at"),
                last_ok=meta.get("last_ok"),
                backup_can_write=backup.get("can_write"),
                backup_hint=backup.get("hint"),
                backup_reason=backup.get("reason"))
    if info["can_write"]:
        info["note"] = "" if backup.get("can_write") else "主通道正常；备用通道不可用（不影响使用，少了层保险）"
    elif backup.get("can_write"):
        info["note"] = (f"主通道现在不通（{info.get('hint')}），提交会自动改走备用通道："
                        f"文字不丢，但字体字号可能和原档不一致")
    else:
        note = "现在提交仍会保存到本地待同步队列，等管家在会话里执行一次同步就会写进文档。"
        exported = meta.get("exported_at")
        if exported and info.get("reason") in ("no_token", "no_reply", "sandbox", "other"):
            note = (f"本地凭据导出于 {exported}，现在多半已失效——"
                    f"让管家刷新一次凭据（save-cred）即可恢复。{note}")
        info["note"] = note
    return info


def backup_status(cfg: dict, payload: dict) -> dict:
    """首页用：备份摘要（只读文件目录，不联网）。"""
    return backup.summary(cfg)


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


def stats_summary(cfg: dict, payload: dict) -> dict:
    """首页「连续天数」那格：读缓存，不联网。"""
    return stats_mod.summary(cfg)


def refresh_stats(cfg: dict, payload: dict) -> dict:
    """页面上点「刷新历史」：联网重读文档全文（约 16 秒），重建统计。"""
    data = stats_mod.refresh(cfg, force=True)
    st = stats_mod.streak(stats_mod.dates_of(data), date.today())
    st.update(total_scanned=data.get("total_days") or 0, source=data.get("source"),
              built_at=data.get("built_at"), error=data.get("error") or "")
    st["message"] = (f"已重读文档：{st['total_scanned']} 天有记录"
                     + (f"；读取出错：{st['error']}" if st.get("error") else ""))
    return st


def review_generate(cfg: dict, payload: dict) -> dict:
    """生成一周回顾。payload: {date?, force?, write_doc?}"""
    raw = (payload.get("date") or "").strip()
    day = None
    if raw:
        try:
            day = datetime.strptime(raw, "%Y-%m-%d").date()
        except ValueError:
            raise ValueError("日期格式应为 YYYY-MM-DD")
    return review_mod.generate(cfg, day, force=bool(payload.get("force")),
                               write_doc=payload.get("write_doc") is not False)


def review_list(cfg: dict, payload: dict) -> dict:
    return {"reviews": review_mod.listing(), "pending": review_mod.due() or ""}


MODULE = {
    "name": "diary",
    "title": "日记",
    "desc": "五段式日记，提交后按原档格式追加到腾讯文档末尾",
    "default_time": "21:00",
    "api": {"submit": handle_submit, "sync": handle_sync, "records": list_records,
            "capability": capability, "backup": backup_status,
            "stats": stats_summary, "refresh-stats": refresh_stats,
            "review": review_generate, "reviews": review_list},
    "reminder": build_reminder,
}
