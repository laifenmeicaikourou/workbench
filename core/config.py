"""配置加载：根目录 config.json 覆盖内置默认值。"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config.json"
DATA_DIR = ROOT / "data"

DEFAULTS: dict = {
    "server": {"host": "127.0.0.1", "port": 8765},
    "reminders": {},
    "modules": {},
    "tencent_docs": {"python": "python", "skill_dir": ""},
}


def _deep_merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load() -> dict:
    cfg = DEFAULTS
    if CONFIG_PATH.exists():
        try:
            cfg = _deep_merge(DEFAULTS, json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
        except json.JSONDecodeError as exc:  # 配置坏了就退回默认值，不阻塞启动
            print(f"[warn] config.json 解析失败({exc})，使用默认配置")
    return cfg


def module_cfg(cfg: dict, name: str) -> dict:
    return (cfg.get("modules") or {}).get(name) or {}
