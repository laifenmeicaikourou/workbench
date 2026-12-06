"""记账模块：只做提醒与手动记录。

边界（已确认）：支付宝、微信的个人账单没有可用查询接口（微信支付 API 仅商户、支付宝开放平台需
商户资质），因此本模块不抓取任何账单、不假设接口存在，只提供「今天记了没有」的提醒与手工登记。
数据目录：data/money/records/
"""
from __future__ import annotations

from datetime import date, datetime

from core import storage

BOX = "records"


def _records() -> list[dict]:
    return storage.list_records("money", BOX)


def _today_key() -> str:
    return date.today().isoformat()


def list_records(cfg: dict, payload: dict) -> dict:
    rows = sorted(_records(), key=lambda r: (r.get("date", ""), r.get("created_at", "")), reverse=True)
    today = [r for r in rows if r.get("date") == _today_key()]
    spend = 0.0
    income = 0.0
    for r in rows:
        try:
            amount = float(r.get("amount") or 0)
        except (TypeError, ValueError):
            continue
        if r.get("kind") == "收入":
            income += amount
        else:
            spend += amount
    return {"records": rows[:50], "today_count": len(today),
            "total_spend": round(spend, 2), "total_income": round(income, 2)}


def add_record(cfg: dict, payload: dict) -> dict:
    raw_date = (payload.get("date") or "").strip() or _today_key()
    try:
        datetime.strptime(raw_date, "%Y-%m-%d")
    except ValueError:
        raise ValueError("日期格式应为 YYYY-MM-DD")

    kind = (payload.get("kind") or "支出").strip()
    if kind not in ("支出", "收入"):
        raise ValueError("类型只能是 支出 或 收入")

    amount_raw = (payload.get("amount") or "").strip()
    amount = None
    if amount_raw:
        try:
            amount = float(amount_raw)
        except ValueError:
            raise ValueError("金额要填数字")
        if amount < 0:
            raise ValueError("金额不能是负数")

    note = (payload.get("note") or "").strip()
    if amount is None and not note:
        raise ValueError("金额和备注至少填一个")

    record = {"date": raw_date, "kind": kind, "amount": amount,
              "category": (payload.get("category") or "").strip(), "note": note}
    path = storage.write_record("money", record, BOX)
    return {"id": record["id"], "saved": str(path.name), "message": "已记一笔"}


def build_reminder(cfg: dict) -> dict:
    today = [r for r in _records() if r.get("date") == _today_key()]
    if not today:
        # 账目多数记在用户自己的软件里，本地没有记录不代表没记账，只说该记了
        return {"text": "该记账了。记录在您自己的记账软件里，这里只负责催", "href": "/modules/money/"}
    spend = 0.0
    for r in today:
        if r.get("kind") != "收入":
            try:
                spend += float(r.get("amount") or 0)
            except (TypeError, ValueError):
                pass
    return {"text": f"今天已记 {len(today)} 笔，支出合计 {round(spend, 2)} 元", "href": "/modules/money/"}


MODULE = {
    "name": "money",
    "title": "记账",
    "desc": "每天 22:00 提醒记账；记账本身在您自己的软件里做，本模块只催",
    "default_time": "22:00",
    "api": {"records": list_records, "add": add_record},
    "reminder": build_reminder,
}
