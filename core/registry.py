"""模块注册表：扫描 modules/ 目录，自动发现模块。

新增一个功能模块 = 在 modules/ 下建一个包，暴露 MODULE 字典，无需改核心代码。
MODULE 契约：
    {
      "name": "diary",                  # 必须与包名一致，决定 data/ 子目录
      "title": "日记",                   # 页面显示名
      "route": "/modules/diary",        # 前端页面入口
      "api": {"submit": fn, "sync": fn},# 可选，键名即 POST /api/<name>/<key>
      "reminder": fn,                   # 可选，返回 dict(text=..., href=...)
      "default_time": "21:00",          # 可选，默认提醒时间
    }
"""
from __future__ import annotations

import importlib
from pathlib import Path

from .config import ROOT

MODULES_DIR = ROOT / "modules"


def discover() -> dict[str, dict]:
    found: dict[str, dict] = {}
    if not MODULES_DIR.exists():
        return found
    for entry in sorted(MODULES_DIR.iterdir()):
        if not entry.is_dir() or entry.name.startswith(("_", ".")):
            continue
        if not (entry / "__init__.py").exists():
            continue
        try:
            mod = importlib.import_module(f"modules.{entry.name}")
        except Exception as exc:  # 单个模块坏掉不影响其他模块加载
            print(f"[warn] 模块 {entry.name} 加载失败：{exc}")
            continue
        spec = getattr(mod, "MODULE", None)
        if isinstance(spec, dict) and spec.get("name"):
            found[spec["name"]] = spec
    return found


def enabled_modules(cfg: dict) -> dict[str, dict]:
    """按 config.json 的 enabled 开关过滤。

    顺序也跟 config 走（写在前面的先出现，没写的排后面）——
    首页卡片怎么排，改 config 里的先后就行，不用动代码。
    """
    mods = discover()
    conf = cfg.get("modules") or {}
    order = list(conf.keys())
    active = {}
    for name in order + [n for n in mods if n not in order]:
        spec = mods.get(name)
        if not isinstance(spec, dict):
            continue
        if (conf.get(name) or {}).get("enabled", True):
            active[name] = spec
    return active
