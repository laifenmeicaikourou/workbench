#!/usr/bin/env python
"""个人工作台入口。

用法：
    python workbench.py serve            启动网页（默认 http://127.0.0.1:8765）
    python workbench.py remind           打印当日提醒（可挂到系统计划任务）
    python workbench.py status           查看各模块待同步情况
    python workbench.py sync [模块名]     把待同步记录写回外部系统
    python workbench.py doctor           检查环境与凭据
    python workbench.py save-cred        把当前会话凭据存到本地（供独立启动的服务用）
    python workbench.py save-openapi <Client-Id> <Access-Token> <Open-Id>
                                         存开放平台三件套（备用通道，Token 30 天到期换一次）
    python workbench.py autosync         有积压就同步一次（管家进会话先跑）
    python workbench.py backup [-f]      备份日记：线上全文 + 本地副本（-f 强制重备）
    python workbench.py backup list      看现有备份清单
    python workbench.py stats [--refresh] 连续天数、历史最长、每月写了几天
    python workbench.py review           生成本周回顾并写进文档末尾
    python workbench.py review --no-doc  只生成本地 Markdown，不碰文档
    python workbench.py review list      看生成过的周回顾
"""
from __future__ import annotations

import sys

from core import config, reminder, storage
from core.registry import discover, enabled_modules

try:  # Windows 控制台默认 GBK，中文会花屏
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass


def cmd_serve() -> int:
    from core import server
    server.serve(config.load())
    return 0


def cmd_remind() -> int:
    cfg = config.load()
    # 到点先把周回顾跑掉（周日 21:30 后；周一补跑上一周）。出错绝不拦提醒本身。
    try:
        from modules.diary import review as rv
        res = rv.auto_run(cfg)
        if res.get("ok") and not res.get("skipped"):
            print(f"[周回顾] {res.get('message')}")
    except Exception as exc:  # noqa: BLE001
        print(f"[周回顾] 没跑成（{type(exc).__name__}: {exc}），不影响下面的提醒")

    text = reminder.render_text(cfg)
    print(text)
    # 另外落一份最新提醒：定时任务弹窗关掉后还能回头看今天该做什么
    try:
        out = config.ROOT / "data" / "remind-latest.txt"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
    except OSError:
        pass
    return 0


def cmd_status() -> int:
    cfg = config.load()
    for item in reminder.status(cfg):
        flag = f"待同步 {item['pending']} 条" if item.get("pending") else "无待同步"
        print(f"[{item.get('time','--:--')}] {item['title']}：{flag}")
    return 0


def cmd_sync(target: str = "") -> int:
    cfg = config.load()
    mods = enabled_modules(cfg)
    if target and target not in mods:
        print(f"没有模块 {target}")
        return 2
    for name, spec in mods.items():
        if target and name != target:
            continue
        fn = (spec.get("api") or {}).get("sync")
        if not callable(fn):
            print(f"{name}：该模块没有同步动作")
            continue
        res = fn(cfg, {})
        print(f"{name}：{res.get('message')}")
    return 0


def cmd_doctor() -> int:
    cfg = config.load()
    print(f"Python      : {sys.version.split()[0]}")
    print(f"配置文件    : {config.CONFIG_PATH}")

    mods = discover()
    active = enabled_modules(cfg)
    print(f"已发现模块  : {', '.join(mods) or '无'}")
    print(f"已启用模块  : {', '.join(active) or '无'}")

    for name in active:
        pending = len(storage.list_records(name, storage.INBOX))
        print(f"  - {name}: 待同步 {pending} 条，数据目录 data/{name}/")

    try:
        from modules.diary import sync_tencent as td
        info = td.doctor(cfg)
        print(f"腾讯文档凭据: {'就绪' if info.get('ok') else '不可用'}"
              f"（{info.get('skill_dir') or info.get('reason')}）")
    except Exception as exc:
        print(f"腾讯文档凭据: 检查失败 {exc}")
    return 0


def cmd_autosync() -> int:
    """有积压就同步，没积压就安静退出。管家每次进会话先跑这条。"""
    cfg = config.load()
    touched = 0
    for name, spec in enabled_modules(cfg).items():
        pending = len(storage.list_records(name, storage.INBOX))
        if not pending:
            continue
        fn = (spec.get("api") or {}).get("sync")
        if not callable(fn):
            continue
        try:
            res = fn(cfg, {})
        except Exception as exc:
            print(f"{name}：同步异常 {type(exc).__name__}: {exc}")
            continue
        print(f"{name}：{res.get('message')}（原积压 {pending} 条）")
        touched += 1
    if not touched:
        print("无待同步")
    return 0


def cmd_save_cred() -> int:
    """把当前会话的腾讯文档凭据存一份到本地，供双击启动的服务使用。"""
    from modules.diary import sync_tencent as td
    res = td.save_cred()
    print(res.get("message"))
    return 0 if res.get("ok") else 1


def cmd_save_openapi(rest: list[str]) -> int:
    """保存开放平台三件套（Client-Id / Access-Token / Open-Id），供备用通道用。"""
    from modules.diary import sync_openapi as oa
    if len(rest) < 3:
        print("用法：python workbench.py save-openapi <Client-Id> <Access-Token> <Open-Id>")
        return 1
    res = oa.save_credentials(rest[0], rest[1], rest[2])
    print(res.get("message"))
    return 0 if res.get("ok") else 1


def cmd_stats(refresh: bool = False) -> int:
    """看连续天数与记录分布。--refresh 才联网重读文档（约 20 秒），否则吃快照。"""
    from collections import Counter
    from datetime import date

    from modules.diary import stats as st_mod
    cfg = config.load()
    data = st_mod.refresh(cfg, force=True) if refresh else st_mod.load(cfg)
    dates = st_mod.dates_of(data)
    st = st_mod.streak(dates, date.today())

    print(f"统计来源：{data.get('source')}（{data.get('src_name') or '—'}）  生成于 {data.get('built_at')}")
    if data.get("error"):
        print(f"读取告警：{data['error']}")
    print(f"有记录的天数：{st['total_days']} 天")
    print(f"当前连续    ：{st['current']} 天（今天{'已写' if st['today_done'] else '还没写'}）")
    print(f"历史最长    ：{st['best']} 天")
    if st["last_date"]:
        print(f"上次记录    ：{st['last_date']}（{st['gap_days']} 天前）")
    print("--- 每月写了几天 ---")
    for month, n in sorted(Counter(d[:7] for d in dates).items()):
        print(f"  {month}  {n:>2} 天")
    return 0


def cmd_review(rest: list[str]) -> int:
    """生成周回顾。默认写进腾讯文档末尾；--no-doc 只存本地，--force 重做已生成的那周。"""
    import re
    from datetime import datetime

    from modules.diary import review as rv
    cfg = config.load()

    if rest and rest[0] == "list":
        rows = rv.listing()
        if not rows:
            print("还没有生成过周回顾")
            return 0
        for r in rows:
            print(f"{r['week']}  {r['time']}  {r['name']}")
        return 0

    day = None
    for arg in rest:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", arg):
            day = datetime.strptime(arg, "%Y-%m-%d").date()
    force = "-f" in rest or "--force" in rest
    write_doc = "--no-doc" not in rest

    res = rv.generate(cfg, day, force=force, write_doc=write_doc)
    print(res.get("message"))
    if res.get("md"):
        print(f"本地文件：{res['md']}")
    return 0 if res.get("ok") else 1


def cmd_backup(rest: list[str]) -> int:
    """备份日记。不带参数=每天一次（已备过就跳过）；-f 强制；list 看清单。"""
    from modules.diary import backup as bk
    cfg = config.load()
    if rest and rest[0].lower() == "list":
        info = bk.listing(cfg)
        print(f"备份目录：{info['dir']}")
        print(f"自动备份保留：最近 {info['keep']} 份（手打的不动）")
        for f in info["files"]:
            print(f"  [{f['kind']}] {f['name']}  {f['size']} 字节  {f['time']}")
        return 0
    res = bk.run(cfg, force=bool(rest and rest[0] in ("-f", "--force")))
    print(res.get("message"))
    return 0 if res.get("ok") else 1


def main(argv: list[str]) -> int:
    cmd = (argv[1] if len(argv) > 1 else "serve").lower()
    rest = argv[2:]
    if cmd == "serve":
        return cmd_serve()
    if cmd == "remind":
        return cmd_remind()
    if cmd == "status":
        return cmd_status()
    if cmd == "sync":
        return cmd_sync(rest[0] if rest else "")
    if cmd == "doctor":
        return cmd_doctor()
    if cmd == "save-cred":
        return cmd_save_cred()
    if cmd == "save-openapi":
        return cmd_save_openapi(rest)
    if cmd == "autosync":
        return cmd_autosync()
    if cmd == "backup":
        return cmd_backup(rest)
    if cmd == "stats":
        return cmd_stats("-f" in rest or "--refresh" in rest)
    if cmd == "review":
        return cmd_review(rest)
    print(__doc__)
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
