"""各模块数据的物理隔离存储。

每个模块只拥有 data/<模块名>/ 这一棵树，模块之间不共享目录、互不读取：
    data/<模块>/inbox/    待同步记录（JSON，一条一文件）
    data/<模块>/synced/   已同步记录
"""
from __future__ import annotations

import json
import os
import uuid
from datetime import datetime
from pathlib import Path

from .config import DATA_DIR

INBOX = "inbox"
SYNCED = "synced"


def module_root(name: str) -> Path:
    root = DATA_DIR / name
    for sub in (INBOX, SYNCED):
        (root / sub).mkdir(parents=True, exist_ok=True)
    return root


def new_id() -> str:
    return datetime.now().strftime("%Y%m%d%H%M%S") + "-" + uuid.uuid4().hex[:6]


def write_record(module: str, record: dict, box: str = INBOX) -> Path:
    record.setdefault("id", new_id())
    record.setdefault("created_at", datetime.now().isoformat(timespec="seconds"))
    root = module_root(module) / box
    root.mkdir(parents=True, exist_ok=True)  # 允许模块自定义分类目录
    path = root / f"{record['id']}.json"
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)  # 原子落盘，避免半截文件
    return path


def list_records(module: str, box: str = INBOX) -> list[dict]:
    out: list[dict] = []
    folder = module_root(module) / box
    if not folder.exists():
        return out
    for p in sorted(folder.glob("*.json"), reverse=True):
        try:
            out.append(json.loads(p.read_text(encoding="utf-8")))
        except json.JSONDecodeError:
            continue
    return out


def move_record(module: str, record_id: str, from_box: str, to_box: str) -> None:
    src = module_root(module) / from_box / f"{record_id}.json"
    dst = module_root(module) / to_box / f"{record_id}.json"
    if src.exists():
        os.replace(src, dst)


def mark_record(module: str, record_id: str, **fields) -> None:
    path = module_root(module) / INBOX / f"{record_id}.json"
    if not path.exists():
        return
    record = json.loads(path.read_text(encoding="utf-8"))
    record.update(fields)
    write_record(module, record, INBOX)


def update_record(module: str, record_id: str, box: str, **fields) -> dict | None:
    """就地更新某条记录（任意分类目录），返回更新后的记录。"""
    path = module_root(module) / box / f"{record_id}.json"
    if not path.exists():
        return None
    record = json.loads(path.read_text(encoding="utf-8"))
    record.update(fields)
    write_record(module, record, box)
    return record
