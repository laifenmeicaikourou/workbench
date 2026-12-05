"""极简 HTTP 服务：只服务本机 http://127.0.0.1:<port>，无第三方依赖。

路由：
    GET  /                        → 模块导航首页
    GET  /modules/<name>/         → 该模块的页面（modules/<name>/templates/index.html）
    GET  /api/status              → 各模块提醒 + 待同步计数
    GET  /api/<name>/pending      → 该模块待同步记录
    POST /api/<name>/<action>     → 转发到模块 MODULE["api"][<action>]
"""
from __future__ import annotations

import json
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from . import reminder
from .config import ROOT
from .registry import enabled_modules

INDEX_HTML = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>个人工作台</title>
<style>
 body{margin:0;font-family:-apple-system,"Segoe UI","Microsoft YaHei",sans-serif;background:#f6f7f9;color:#1f2328}
 .wrap{max-width:760px;margin:0 auto;padding:40px 20px}
 h1{font-size:22px;margin:0 0 6px}
 p.sub{color:#6b7280;font-size:13px;margin:0 0 28px}
 .card{display:block;background:#fff;border:1px solid #e5e7eb;border-radius:10px;padding:18px 20px;margin-bottom:12px;text-decoration:none;color:inherit}
 .card:hover{border-color:#9ca3af}
 .card h2{font-size:15px;margin:0 0 4px}
 .card span{font-size:13px;color:#6b7280}
 .off{opacity:.5;cursor:not-allowed}
</style></head><body><div class="wrap">
<h1>个人工作台</h1><p class="sub">各模块数据独立存放，互不读取。</p>
<!--CARDS-->
</div></body></html>"""


def _index_page(cfg: dict) -> bytes:
    cards = []
    for name, spec in enabled_modules(cfg).items():
        cards.append(
            f'<a class="card" href="/modules/{name}/"><h2>{spec.get("title", name)}</h2>'
            f'<span>{(spec.get("desc") or "")}</span></a>'
        )
    for name, title in (("money", "记账"), ("csdn", "CSDN 文章")):
        if name not in enabled_modules(cfg):
            cards.append(f'<div class="card off"><h2>{title}</h2><span>未启用</span></div>')
    return INDEX_HTML.replace("<!--CARDS-->", "\n".join(cards)).encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    cfg: dict = {}
    server_version = "Workbench"

    def log_message(self, fmt, *args):  # 静音默认访问日志
        pass

    # ---------- 工具 ----------
    def _send(self, code: int, body: bytes, ctype: str = "application/json; charset=utf-8"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        self.send_header("Pragma", "no-cache")
        self.send_header("Expires", "0")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code: int = 200):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"))

    # ---------- GET ----------
    def do_GET(self):
        path = urlparse(self.path).path.rstrip("/") or "/"
        mods = enabled_modules(self.cfg)

        if path == "/":
            return self._send(200, _index_page(self.cfg), "text/html; charset=utf-8")

        if path == "/api/status":
            return self._json(reminder.status(self.cfg))

        # GET /api/<模块>/<读动作> → 转发到模块 api 里同名可调用对象
        parts = [p for p in path.split("/") if p]
        if len(parts) == 3 and parts[0] == "api" and parts[1] in mods:
            fn = (mods[parts[1]].get("api") or {}).get(parts[2])
            if callable(fn):
                try:
                    return self._json(fn(self.cfg, {}))
                except Exception as exc:
                    return self._json({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, 500)

        for name in mods:
            if path == f"/modules/{name}":
                tpl = ROOT / "modules" / name / "templates" / "index.html"
                if tpl.exists():
                    mc = (self.cfg.get("modules") or {}).get(name) or {}
                    html = tpl.read_text(encoding="utf-8").replace(
                        "{{MODULE_CFG}}", json.dumps(mc, ensure_ascii=False)
                    )
                    return self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
                return self._json({"ok": False, "error": f"缺少模板 {tpl}"}, 404)
            if path == f"/api/{name}/pending":
                from . import storage
                return self._json(storage.list_records(name, storage.INBOX))

        return self._json({"ok": False, "error": "not found"}, 404)

    # ---------- POST ----------
    def do_POST(self):
        path = urlparse(self.path).path.rstrip("/")
        parts = [p for p in path.split("/") if p]
        if len(parts) != 3 or parts[0] != "api":
            return self._json({"ok": False, "error": "bad route"}, 404)
        _, name, action = parts
        spec = enabled_modules(self.cfg).get(name)
        if not spec:
            return self._json({"ok": False, "error": f"模块 {name} 未启用"}, 404)
        fn = (spec.get("api") or {}).get(action)
        if not callable(fn):
            return self._json({"ok": False, "error": f"{name} 无 {action} 动作"}, 404)

        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8") or "{}")
        except json.JSONDecodeError:
            return self._json({"ok": False, "error": "请求体不是合法 JSON"}, 400)

        try:
            result = fn(self.cfg, payload)
            result.setdefault("ok", True)
            return self._json(result)
        except ValueError as exc:
            return self._json({"ok": False, "error": str(exc)}, 400)
        except Exception as exc:
            traceback.print_exc()
            return self._json({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, 500)


def serve(cfg: dict) -> None:
    Handler.cfg = cfg
    host = (cfg.get("server") or {}).get("host", "127.0.0.1")
    port = int((cfg.get("server") or {}).get("port", 8765))
    httpd = ThreadingHTTPServer((host, port), Handler)
    print(f"工作台已启动：http://{host}:{port}")
    print("Ctrl+C 停止")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
    finally:
        httpd.server_close()
