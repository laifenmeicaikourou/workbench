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

from . import done as done_store
from . import reminder
from .config import ROOT
from .registry import enabled_modules

INDEX_HTML = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>个人工作台</title>
<link rel="stylesheet" href="/assets/theme.css">
<style>
 .today{font-size:13px;color:var(--muted);margin:0}
</style></head><body>
<div class="wrap">
  <div class="hdr">
    <div>
      <h1>个人工作台</h1>
      <p class="today" id="today">—</p>
    </div>
    <div class="tools"><button class="ghost" type="button" id="theme" title="切换深浅色">深浅</button></div>
  </div>

  <div class="metrics" id="metrics">
    <div class="metric"><div class="lb">今天</div><div class="nm" id="m-today">—</div><div class="ft" id="m-today-ft"></div></div>
    <div class="metric"><div class="lb">连续天数</div><div class="nm" id="m-streak">—</div><div class="ft" id="m-streak-ft"></div></div>
    <div class="metric"><div class="lb">待同步</div><div class="nm" id="m-pending">—</div><div class="ft">存本地没进文档</div></div>
    <div class="metric"><div class="lb">文档 &amp; 备份</div><div class="nm" id="m-doc">—</div><div class="ft" id="m-doc-ft"></div></div>
  </div>

  <div class="sec">
    <h2>模块</h2>
    <div class="tiles" id="tiles"><!--CARDS--></div>
  </div>

  <div class="sec">
    <h2>今日提醒 <span class="hint" id="remind-count"></span></h2>
    <div class="panel" id="remind"><div class="empty">读取中…</div></div>
  </div>

  <div class="sec">
    <h2>备份 &amp; 统计</h2>
    <div class="panel" id="backups"><div class="empty">读取中…</div></div>
  </div>
</div>
<script>
(function(){
  var el = function(id){ return document.getElementById(id); };
  var themeBtn = el("theme");
  var saved = localStorage.getItem("wb-theme");
  if (saved) document.documentElement.setAttribute("data-theme", saved);
  themeBtn.addEventListener("click", function(){
    var now = document.documentElement.getAttribute("data-theme");
    if (!now) now = matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
    var next = now === "dark" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", next);
    localStorage.setItem("wb-theme", next);
  });

  var d = new Date();
  var wk = ["星期日","星期一","星期二","星期三","星期四","星期五","星期六"];
  el("today").textContent = "今天是 " + d.getFullYear() + "年" + (d.getMonth()+1) + "月" + d.getDate() + "日 " + wk[d.getDay()];

  function setMetric(id, value, unit, foot, cls){
    var box = el(id);
    box.innerHTML = value + (unit ? "<small>" + unit + "</small>" : "");
    var card = box.closest(".metric");
    card.className = "metric" + (cls ? " " + cls : "");
    if (foot !== undefined && el(id + "-ft")) el(id + "-ft").textContent = foot;
  }

  var get = function(u){ return fetch(u).then(function(r){ return r.json(); }).catch(function(){ return null; }); };

  function renderBackups(bk, st){
    var box = el("backups");
    var rows = "";
    if (bk && bk.recent && bk.recent.length) {
      rows = bk.recent.map(function(f){
        return '<div class="row"><span>' + f.name + '<span class="hint"> · ' + f.kind + '</span></span>' +
          '<span class="r mono">' + f.time + ' · ' + f.kb + ' KB</span></div>';
      }).join("") + '<div class="row"><span class="hint">自动备份各留 ' + bk.keep + ' 份，手打快照 ' +
        bk.manual_count + ' 份不动</span><span class="r"></span></div>';
    } else {
      rows = '<div class="row"><span class="hint">还没自动备份过，下次写日记时会自动备一份</span><span class="r"></span></div>';
    }
    var scan = (st && st.total_scanned)
      ? "历史统计：扫到 " + st.total_scanned + " 天有记录（" +
        (st.source === "online" ? "现读线上" : "来自快照") +
        (st.built_at ? " " + st.built_at.replace("T", " ").slice(5, 16) : "") + "）"
      : "历史统计还没建立";
    rows += '<div class="row"><span class="hint">' + scan + '</span><span class="r">' +
      '<a href="#" id="btn-refresh-stats">重新统计</a> · <a href="#" id="btn-review">生成周回顾</a></span></div>';
    box.innerHTML = '<div class="rows">' + rows + '</div>';

    var rf = el("btn-refresh-stats");
    if (rf) rf.addEventListener("click", function(e){
      e.preventDefault();
      box.querySelector(".rows .row:last-child .r").innerHTML = '<span class="hint">正在读文档，约 20 秒…</span>';
      get("/api/diary/refresh-stats").then(function(r){
        if (!r) { box.querySelector(".rows .row:last-child .r").textContent = "没读成，稍后再试"; return; }
        renderBackups(bk, r);
      });
    });

    var rv = el("btn-review");
    if (rv) rv.addEventListener("click", function(e){
      e.preventDefault();
      rv.textContent = "正在生成…";
      fetch("/api/diary/review", {method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify({})}).then(function(x){ return x.json(); }).then(function(r){
        rv.textContent = "生成周回顾";
        alert((r && r.message) || (r && r.error) || "没生成出来");
        if (r && r.ok) location.reload();
      }).catch(function(){ rv.textContent = "生成周回顾"; alert("生成失败，看命令行日志"); });
    });
  }

  function remindCount(list){
    var box = el("remind-count");
    if (!box) return;
    var n = list.filter(function(m){ return m.done; }).length;
    box.textContent = list.length ? n + "/" + list.length + " 已完成" : "";
  }

  function renderRemind(list){
    var box = el("remind");
    if (!list || !list.length) {
      box.innerHTML = '<div class="empty">今天没有提醒项</div>';
      remindCount([]);
      return;
    }
    box.innerHTML = '<div class="rows">' + list.map(function(m){
      var when = m.time ? '<span class="mono">' + m.time + '</span> ' : "";
      var at = m.done && m.done_at ? '<span class="hint"> 勾于 ' + m.done_at.slice(0, 5) + '</span>' : "";
      var href = m.href ? '<a href="' + m.href + '" target="_blank" rel="noopener">打开</a>' : "";
      return '<div class="row rem' + (m.done ? " done" : "") + '">' +
        '<label class="chk"><input type="checkbox" data-key="' + m.key + '"' + (m.done ? " checked" : "") + '>' +
        '<span class="tx">' + when + m.title + '：' + (m.text || "") + at + '</span></label>' +
        '<span class="r">' + href + '</span></div>';
    }).join("") + "</div>";
    remindCount(list);

    Array.prototype.forEach.call(box.querySelectorAll("input[type=checkbox]"), function(cb){
      cb.addEventListener("change", function(){
        var key = cb.getAttribute("data-key");
        cb.disabled = true;
        fetch("/api/reminder/toggle", {method: "POST", headers: {"Content-Type": "application/json"},
          body: JSON.stringify({key: key, done: cb.checked})}).then(function(r){ return r.json(); })
          .then(function(r){
            if (!r || !r.ok) { cb.checked = !cb.checked; cb.disabled = false; return; }
            get("/api/status").then(renderRemind);
          }).catch(function(){ cb.checked = !cb.checked; cb.disabled = false; });
      });
    });
  }

  Promise.all([get("/api/status"), get("/api/diary/records"), get("/api/diary/backup"),
               get("/api/diary/stats")]).then(function(res){
    var status = res[0], records = res[1], backup = res[2], st = res[3];
    var diary = (status || []).filter(function(m){ return m.module === "diary"; })[0];

    var pending = diary ? (diary.pending || 0) : 0;
    var todayDone = false;
    if (records && records.records) {
      var key = d.getFullYear() + "-" + String(d.getMonth()+1).padStart(2,"0") + "-" + String(d.getDate()).padStart(2,"0");
      todayDone = records.records.some(function(r){ return r.date === key; });
    }
    var dtime = (diary && diary.time) || "";
    setMetric("m-today", todayDone ? "已写" : "未写", "", todayDone ? "今天的五段已进文档" : (dtime ? dtime + " 提醒，写完直接进文档" : "写完直接进文档"), todayDone ? "good" : "warn");

    if (st && typeof st.current === "number") {
      var scls = st.today_done ? "good" : (st.current ? "" : "warn");
      setMetric("m-streak", String(st.current), " 天", st.hint || "", scls);
    } else {
      setMetric("m-streak", "—", "", "统计还没建，下面点「重新统计」");
    }
    setMetric("m-pending", String(pending), " 条", pending ? "点下面日记去同步" : "全部已进文档", pending ? "warn" : "");

    if (backup && backup.last && backup.last.paragraphs) {
      var words = backup.last.chars;
      var foot = "约 " + words.toLocaleString() + " 字 · 备份 " +
        (backup.has_today ? "今日已备" : "待备") + (backup.last.time ? " " + backup.last.time : "");
      setMetric("m-doc", String(backup.last.paragraphs), " 段", foot, backup.has_today ? "" : "warn");
    } else {
      setMetric("m-doc", "—", "", "还没备份过");
    }

    renderRemind(status);
    renderBackups(backup, st);
  });
})();
</script>
</body></html>"""


ASSETS = ROOT / "assets"
_TYPES = {".css": "text/css; charset=utf-8", ".js": "application/javascript; charset=utf-8",
          ".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon",
          ".woff2": "font/woff2"}


def _asset(path: str) -> tuple[bytes, str] | None:
    """读 assets/ 下的静态文件；只认白名单后缀，挡掉 ../ 越界。"""
    name = path.split("/assets/", 1)[-1]
    if not name or ".." in name or "/" in name or "\\\\" in name:
        return None
    target = ASSETS / name
    ctype = _TYPES.get(target.suffix.lower())
    if not ctype or not target.is_file():
        return None
    try:
        return target.read_bytes(), ctype
    except OSError:
        return None


def _index_page(cfg: dict) -> bytes:
    cards = []

    def hidden(spec: dict) -> bool:
        # hide_on_home：只在提醒里出现、不需要页面的模块（如记账只做催办）
        return bool((spec or {}).get("hide_on_home"))

    for name, spec in enabled_modules(cfg).items():
        if hidden(spec):
            continue
        cards.append(
            f'<a class="tile" href="/modules/{name}/"><div class="tt"><b>{spec.get("title", name)}</b>'
            f'<span>{((cfg.get("reminders") or {}).get(name) or spec.get("default_time") or "")}</span></div>'
            f'<p>{(spec.get("desc") or "")}</p><span class="go">进去 →</span></a>'
        )
    for name in ("money", "csdn"):
        spec = (cfg.get("modules") or {}).get(name) or {}
        title = spec.get("title") or name
        if name in enabled_modules(cfg) or hidden(spec):
            continue
        url = spec.get("external_url") or ""
        if url:
            # 外链卡片：不接平台接口，点了直接去官网那一页（凭据不用交给本机）
            label = spec.get("external_label") or "去官网 →"
            cards.append(
                f'<a class="tile" href="{url}" target="_blank" rel="noopener">'
                f'<div class="tt"><b>{title}</b><span>官网</span></div>'
                f'<p>{(spec.get("desc") or "")}</p><span class="go">{label}</span></a>'
            )
            continue
        desc = spec.get("desc") or "这块还没打开"
        cards.append(f'<div class="tile off"><div class="tt"><b>{title}</b><span>还没打开</span></div>'
                     f'<p>{desc}</p><p class="hint" style="margin-top:auto;padding-top:10px">想用跟我说一声，打开就行</p></div>')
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

    def _read_json(self):
        """读 POST 的 JSON 体，非法就返回 None。"""
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            data = json.loads(raw.decode("utf-8") or "{}")
        except (json.JSONDecodeError, UnicodeDecodeError):
            return None
        return data if isinstance(data, dict) else None

    # ---------- GET ----------
    def do_GET(self):
        path = urlparse(self.path).path.rstrip("/") or "/"
        mods = enabled_modules(self.cfg)

        if path == "/":
            return self._send(200, _index_page(self.cfg), "text/html; charset=utf-8")

        if path.startswith("/assets/"):
            got = _asset(path)
            if got is None:
                return self._json({"ok": False, "error": "not found"}, 404)
            body, ctype = got
            return self._send(200, body, ctype)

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

        # /api/reminder/toggle —— 今日提醒勾选，不属于任何模块，单独处理
        if parts[1] == "reminder" and parts[2] == "toggle":
            payload = self._read_json()
            if payload is None:
                return self._json({"ok": False, "error": "请求体不是合法 JSON"}, 400)
            key = str(payload.get("key") or "").strip()
            if not key:
                return self._json({"ok": False, "error": "缺少提醒项名称"}, 400)
            if "done" in payload:
                state = bool(payload.get("done"))
                try:
                    items = done_store.set_done(key, state)
                except ValueError as exc:
                    return self._json({"ok": False, "error": str(exc)}, 400)
            else:
                state = done_store.toggle(key)
                items = done_store.load()
            keys = [str(i.get("key")) for i in reminder.status(self.cfg)]
            return self._json({"ok": True, "key": key, "done": state,
                               "done_at": items.get(key, ""),
                               "summary": done_store.summary(keys)})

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
