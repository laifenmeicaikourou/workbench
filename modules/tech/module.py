"""科技情报：GitHub 当日 / 本周热门项目 + AI 动态，中英文对照。

只在用户点「抓取最新」时联网（POST /api/tech/refresh），结果落
data/tech/cache.json；页面读缓存，不重复打接口。

数据来源（2026-12-06 本机实测）：
    GitHub Search API    当日 / 本周热门（官方没有 Trending 接口，且 github.com/trending 本机直连超时）
    量子位 / 爱范儿 / 钛媒体 / 雷峰网 / InfoQ / IT之家   AI 动态（中文）
    TechCrunch / The Verge / OpenAI News / Hacker News    AI 动态（英文）
    翻译 MyMemory 免费接口：匿名有每日额度，用尽时只显示英文，页面如实提示，不假装翻过

已知边界（不臆测）：
    「当日热门」= 过去 24 小时新建、星数最多的仓库；不是官方 Trending 的「24 小时涨星最快」。
    老项目今天爆火会漏掉 —— 要靠每天存星数算增量才补得上，本版没做。
"""
from __future__ import annotations

import html
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path

DATA = Path(__file__).resolve().parents[2] / "data" / "tech"
CACHE = DATA / "cache.json"
TRANS = DATA / "translate-cache.json"
TRANS_STATE = DATA / "translate-state.json"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")
GITHUB_SEARCH = "https://api.github.com/search/repositories"
MYMEMORY = "https://api.mymemory.translated.net/get"

# 源：名称 / 地址 / 是否只留 AI 相关 / 是否中文
SOURCES = [
    ("量子位", "https://www.qbitai.com/feed", False, True),
    ("爱范儿", "https://www.ifanr.com/feed", True, True),
    ("钛媒体", "https://www.tmtpost.com/feed", True, True),
    ("雷峰网", "https://www.leiphone.com/feed", True, True),
    ("InfoQ", "https://www.infoq.cn/feed", True, True),
    ("IT之家", "https://www.ithome.com/rss", True, True),
    ("TechCrunch", "https://techcrunch.com/feed/", True, False),
    ("The Verge", "https://www.theverge.com/rss/ai-artificial-intelligence/index.xml", False, False),
    ("OpenAI", "https://openai.com/news/rss.xml", False, False),
]
HN = "https://hn.algolia.com/api/v1/search?tags=front_page&hitsPerPage=30"

AI_WORDS = ("ai", "人工智能", "大模型", "模型", "智能体", "agent", "llm", "openai", "deepseek",
            "英伟达", "nvidia", "算力", "机器学习", "深度学习", "chatgpt", "gemini", "claude",
            "生成式", "多模态", "机器人", "推理", "芯片", "gpt", "训练", "开源模型", "agi")

# 实测 24 小时窗口里混进来的空壳仓库特征：外挂、破解、纯 README 营销页
JUNK_WORDS = ("executor", "crack", "keygen", "spoofer", "cheat", "hwid", "aimbot", "mod menu",
              "autofarm", "external menu", "fps booster", "roblox", "autocad", "microsoft project",
              "portable windows", "external overlay", "game script", "bypass", "activator",
              "nsfw", "uncensored", "porn", "onlyfans",
              "free ai api", "free api key", "free ai key", "unlimited free", "免费 api",
              "gta 6", "gta6",
              "免费", "破解", "辅助", "加速器", "去广告", "不限速下载")

BLOCK = re.compile(r"<(item|entry)\b[^>]*>(.*?)</\1>", re.S | re.I)
CJK = re.compile(r"[\u4e00-\u9fff]")


def _has_cjk(text: str) -> bool:
    """描述本来就是中文的（如国内项目），不用翻，直接当译文用。"""
    return bool(CJK.search(text or ""))


# ---------------------------------------------------------------- 网络小工具
def _get(url: str, timeout: int = 15, headers: dict | None = None) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as resp:
        return resp.read()


def _text(block: str, *tags: str) -> str:
    for tag in tags:
        m = re.search(rf"<{tag}\b[^>]*>(.*?)</{tag}>", block, re.S | re.I)
        if not m:
            continue
        raw = m.group(1).strip()
        raw = re.sub(r"^\s*<!\[CDATA\[|\]\]>\s*$", "", raw)
        raw = re.sub(r"<[^>]+>", " ", raw)
        raw = html.unescape(raw)
        raw = re.sub(r"\s+", " ", raw).strip()
        if raw:
            return raw
    return ""


def _link(block: str) -> str:
    m = re.search(r'<link\b[^>]*href="([^"]+)"', block, re.I)
    if m:
        return m.group(1)
    m = re.search(r"<link\b[^>]*>(.*?)</link>", block, re.S | re.I)
    return html.unescape(m.group(1).strip()) if m else ""


def _when(block: str) -> str:
    for tag in ("pubDate", "published", "updated", "dc:date"):
        m = re.search(rf"<{tag}\b[^>]*>(.*?)</{tag}>", block, re.S | re.I)
        if not m:
            continue
        raw = m.group(1).strip()
        try:
            dt = parsedate_to_datetime(raw)
        except (TypeError, ValueError):
            try:
                dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            except ValueError:
                continue
        if dt.tzinfo:
            dt = dt.astimezone().replace(tzinfo=None)
        return dt.strftime("%Y-%m-%d %H:%M")
    return ""


def _has_ai(text: str) -> bool:
    low = text.lower()
    return any(w in low for w in AI_WORDS)


def _is_junk(repo: dict) -> bool:
    """实测教训：24 小时窗口里凑数的大多是空壳仓库。

    特征：几十星、仓库只有几 KB、没 fork、没协议、描述是营销话术。
    注意别砍过头：描述很短但星数很高的（如 openai/mcpfs 2183★「MCP Filesystem Tools」）是真项目。
    """
    desc = (repo.get("desc") or "").lower()
    if any(w in desc for w in JUNK_WORDS):
        return True
    if repo["stars"] < 30:
        return True
    if repo["size"] < 100 and repo["forks"] == 0 and not repo.get("license"):
        return True
    if len(repo.get("desc") or "") < 15 and repo["stars"] < 500:
        return True
    # 关键词堆砌型描述：短、逗号一大堆（实测有「face recognition, sdk, detection, match…」这种）
    if len(repo.get("desc") or "") < 140 and (repo.get("desc") or "").count(",") >= 4:
        return True
    return False


# ---------------------------------------------------------------- GitHub
def _github(days: int, per_page: int = 20) -> list[dict]:
    since = (date.today() - timedelta(days=days)).isoformat()
    query = urllib.parse.quote(f"created:>{since} stars:>30", safe="")
    url = f"{GITHUB_SEARCH}?q={query}&sort=stars&order=desc&per_page={per_page}"
    try:
        data = json.loads(_get(url, timeout=25, headers={"Accept": "application/vnd.github+json"}))
    except urllib.error.HTTPError as exc:
        if exc.code in (403, 429):
            raise RuntimeError("GitHub 每分钟只允许 10 次查询，刚查得太密，等 1 分钟再点一次") from exc
        raise
    out = []
    for it in data.get("items") or []:
        out.append({
            "name": it.get("full_name") or "",
            "url": it.get("html_url") or "",
            "desc": (it.get("description") or "").strip(),
            "lang": it.get("language") or "",
            "stars": int(it.get("stargazers_count") or 0),
            "forks": int(it.get("forks_count") or 0),
            "size": int(it.get("size") or 0),          # KB
            "license": ((it.get("license") or {}) or {}).get("spdx_id") or "",
            "created": (it.get("created_at") or "")[:10],
            "topic": ", ".join((it.get("topics") or [])[:3]),
        })
    return out


def _github_best(windows: tuple[int, ...], want: int = 10) -> tuple[list[dict], int, str]:
    """按窗口从小到大试，够数就停。返回 (项目, 实际窗口天数, 说明)。

    查询次数要省：GitHub 未登录时每秒查询密度一高就 403，所以窗口只给两档，
    且够数立刻停，不为了凑满 10 条把额度用光。
    """
    last: list[dict] = []
    for days in windows:
        rows = [p for p in _github(days) if not _is_junk(p)]
        last = rows or last
        if len(rows) >= want:
            note = "" if days == windows[0] else f"今天新建的太少，已放宽到最近 {days} 天"
            return rows[:want], days, note
    note = f"最近 {windows[-1]} 天里质量达标的项目偏少"
    return last[:want], windows[-1], note


# ---------------------------------------------------------------- 资讯
def _one_feed(src: tuple) -> list[dict]:
    name, url, ai_only, cn = src
    try:
        raw = _get(url, timeout=18)
    except (urllib.error.URLError, TimeoutError, OSError):
        return []
    xml = raw.decode("utf-8", "ignore")
    items = []
    for _, block in BLOCK.findall(xml):
        title = _text(block, "title")
        if not title:
            continue
        desc = _text(block, "description", "summary", "content")
        if ai_only and not _has_ai(title):   # 只按标题筛：摘要里带个「智能」会把汽车新闻放进来
            continue
        items.append({
            "source": name,
            "title": title[:200],
            "summary": desc[:240],
            "url": _link(block),
            "time": _when(block),
            "cn": cn,
        })
    return items


def _hackernews() -> list[dict]:
    try:
        data = json.loads(_get(HN, timeout=15))
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return []
    out = []
    for hit in data.get("hits") or []:
        title = (hit.get("title") or "").strip()
        if not title or not _has_ai(title):
            continue
        out.append({
            "source": "Hacker News",
            "title": title[:200],
            "summary": "",
            "url": hit.get("url") or f"https://news.ycombinator.com/item?id={hit.get('objectID')}",
            "time": (hit.get("created_at") or "")[:16].replace("T", " "),
            "cn": False,
            "points": hit.get("points") or 0,
        })
    return out


def _news(limit: int = 14) -> list[dict]:
    jobs = [(src, ) for src in SOURCES]
    rows: list[dict] = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        for got in pool.map(lambda j: _one_feed(j[0]), jobs):
            rows.extend(got)
    rows.extend(_hackernews())
    # 去重（同标题只留一条）
    seen, uniq = set(), []
    for r in rows:
        key = r["title"].lower()
        if key in seen:
            continue
        seen.add(key)
        uniq.append(r)
    uniq.sort(key=lambda r: r.get("time") or "", reverse=True)

    # 中文源更新频率远高于英文源，按时间排会把英文全挤掉 → 两边各留配额
    cn = [r for r in uniq if r.get("cn")]
    en = [r for r in uniq if not r.get("cn")]
    picked = cn[:9] + en[:6]
    if len(picked) < limit:
        rest = [r for r in uniq if r not in picked]
        picked += rest[:limit - len(picked)]
    picked.sort(key=lambda r: r.get("time") or "", reverse=True)
    return picked[:limit]


# ---------------------------------------------------------------- 翻译
def _load_trans() -> dict:
    if not TRANS.exists():
        return {}
    try:
        data = json.loads(TRANS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_trans(cache: dict) -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    try:
        TRANS.write_text(json.dumps(cache, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass


def _translate_one(text: str) -> str:
    text = (text or "").strip()
    if not text:
        return ""
    brief = text[:420]
    url = f"{MYMEMORY}?q={urllib.parse.quote(brief)}&langpair=en%7Czh-CN&de=workbench@local"
    try:
        data = json.loads(_get(url, timeout=20))
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return ""
    if data.get("responseStatus") not in (200, "200"):
        return ""
    out = ((data.get("responseData") or {}).get("translatedText") or "").strip()
    if not out or "MYMEMORY WARNING" in out.upper() or out.upper() == brief.upper():
        return ""
    return html.unescape(out)


def _translate_many(texts: list[str], cap: int = 24) -> tuple[dict, bool]:
    """返回 (翻译表, 是否额度用尽)。已翻过的直接用缓存；每天额度一次耗尽就不再空打请求。"""
    cache = _load_trans()
    if _quota_spent_today():
        return cache, True
    todo = [t for t in dict.fromkeys(texts) if t and t not in cache][:cap]
    quota_out = False
    if todo:
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(_translate_one, todo))
        blanks = 0
        for src, zh in zip(todo, results):
            if zh:
                cache[src] = zh
            else:
                blanks += 1
        quota_out = blanks >= max(3, len(todo) // 2)
        _save_trans(cache)
        if quota_out:
            _mark_quota_out()
    return cache, quota_out


def _quota_spent_today() -> bool:
    """MyMemory 匿名额度按天算（实测约 5000 字符）。今天用完了就记账，别每次点都白等。"""
    if not TRANS_STATE.exists():
        return False
    try:
        state = json.loads(TRANS_STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return state.get("date") == date.today().isoformat() and bool(state.get("quota_out"))


def _mark_quota_out() -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    try:
        TRANS_STATE.write_text(json.dumps({"date": date.today().isoformat(), "quota_out": True},
                                          ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


# ---------------------------------------------------------------- 对外
def _ago(day: str) -> str:
    try:
        d = date.fromisoformat(day)
    except ValueError:
        return ""
    n = (date.today() - d).days
    return "今天" if n <= 0 else (f"{n} 天前" if n < 30 else f"{n // 30} 个月前")


def load(cfg: dict | None = None, payload: dict | None = None) -> dict:
    """读缓存，供页面展示。没有缓存时给空壳，不联网。

    中文译文以 translate-cache 为准实时补齐：翻译是后补的（今天额度用完、
    明天恢复），缓存里存的空译文不该挡住已经翻好的条目。
    """
    data: dict = {}
    if CACHE.exists():
        try:
            data = json.loads(CACHE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
    if not data:
        return {"ok": True, "empty": True, "fetched_at": "", "daily": [], "weekly": [], "news": [],
                "message": "还没抓过。点上面的「抓取最新」才会联网。"}
    trans = _load_trans()
    missing = 0
    for p in (data.get("daily") or []) + (data.get("weekly") or []):
        desc = p.get("desc") or ""
        if not p.get("desc_zh"):
            p["desc_zh"] = desc if _has_cjk(desc) else trans.get(desc, "")
        p["ago"] = p.get("ago") or _ago(p.get("created") or "")
        if desc and not p["desc_zh"] and not _has_cjk(desc):
            missing += 1
    for n in data.get("news") or []:
        if not n.get("cn") and not n.get("title_zh"):
            n["title_zh"] = trans.get(n.get("title") or "", "")
        if not n.get("cn") and not n.get("title_zh"):
            missing += 1
    # 有译文就不该再喊「额度用完」——抓取当时没翻成，后来补上的也算数
    if data.get("translate_quota_out") and not missing:
        data["translate_quota_out"] = False
    data["ok"] = True
    data["empty"] = False
    return data


def refresh(cfg: dict | None = None, payload: dict | None = None) -> dict:
    """联网抓一遍：GitHub 日榜 / 周榜 + AI 动态，翻译后写缓存。"""
    # 连点保护：刚抓过 90 秒内不再打 GitHub，免得触发限流
    if CACHE.exists():
        try:
            last = json.loads(CACHE.read_text(encoding="utf-8")).get("fetched_at") or ""
            gap = (datetime.now() - datetime.strptime(last, "%Y-%m-%d %H:%M")).total_seconds()
        except (OSError, ValueError):
            gap = 999
        if 0 <= gap < 90:
            out = load(cfg)
            out["message"] = f"刚抓过（{last}），{int(90 - gap)} 秒后再点，免得被 GitHub 限流"
            return out

    errors: list[str] = []
    daily: list[dict] = []
    weekly: list[dict] = []
    d_note = w_note = ""
    with ThreadPoolExecutor(max_workers=3) as pool:
        f_daily = pool.submit(_github_best, (1, 3), 10)
        f_weekly = pool.submit(_github_best, (7, 14), 10)
        f_news = pool.submit(_news, 14)
        try:
            daily, _, d_note = f_daily.result()
        except Exception as exc:  # noqa: BLE001
            errors.append(str(exc) if isinstance(exc, RuntimeError) else f"GitHub 日榜没抓成：{type(exc).__name__}")
        try:
            weekly, _, w_note = f_weekly.result()
        except Exception as exc:  # noqa: BLE001
            errors.append(str(exc) if isinstance(exc, RuntimeError) else f"GitHub 周榜没抓成：{type(exc).__name__}")
        try:
            news = f_news.result()
        except Exception as exc:  # noqa: BLE001
            news = []
            errors.append(f"资讯没抓成：{type(exc).__name__}")
    if not news:
        errors.append("资讯源一个都没返回")

    # 抓失败的那一块沿用上次结果，别把好数据覆盖成空
    old: dict = {}
    if CACHE.exists():
        try:
            old = json.loads(CACHE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            old = {}
    if not daily and (old.get("daily") or []):
        daily = old["daily"]
        d_note = "GitHub 刚被限流，这一块沿用上次抓到的结果"
    if not weekly and (old.get("weekly") or []):
        weekly = old["weekly"]
        w_note = "GitHub 刚被限流，这一块沿用上次抓到的结果"
    if not news and (old.get("news") or []):
        news = old["news"]

    # 需要翻译的：日榜描述 > 周榜描述 > 英文资讯标题
    need = [p.get("desc") for p in daily if p.get("desc")]
    need += [p.get("desc") for p in weekly if p.get("desc")]
    need += [n["title"] for n in news if not n.get("cn")]
    trans, quota_out = _translate_many([t for t in need if t])

    for p in daily + weekly:
        desc = p.get("desc") or ""
        p["desc_zh"] = desc if _has_cjk(desc) else trans.get(desc, "")
        p["ago"] = _ago(p.get("created") or "")
    for n in news:
        n["title_zh"] = "" if n.get("cn") else trans.get(n["title"], "")

    # 还有条目没译文才算「额度用完」，描述本身是中文的不算
    missing = len([p for p in daily + weekly
                   if (p.get("desc") or "") and not p["desc_zh"] and not _has_cjk(p.get("desc") or "")])
    missing += len([n for n in news if not n.get("cn") and not n.get("title_zh")])
    quota_out = quota_out and missing > 0

    payload_out = {
        "fetched_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "daily": daily,
        "weekly": weekly,
        "news": news,
        "daily_note": d_note,
        "weekly_note": w_note,
        "errors": errors,
        "translate_quota_out": quota_out,
        "sources": [s[0] for s in SOURCES] + ["Hacker News"],
    }
    DATA.mkdir(parents=True, exist_ok=True)
    if daily or weekly or news:
        CACHE.write_text(json.dumps(payload_out, ensure_ascii=False, indent=1), encoding="utf-8")
    payload_out["ok"] = True
    payload_out["message"] = (
        f"抓好了：日榜 {len(daily)} · 周榜 {len(weekly)} · 资讯 {len(news)}"
        + ("；中文翻译额度今天用完了，先看英文，明天自动恢复" if quota_out else "")
        + (f"；{errors[0]}" if errors else "")
    )
    return payload_out


MODULE = {
    "name": "tech",
    "title": "科技情报",
    "desc": "GitHub 当日与本周热门项目 + AI 动态，中英文对照；点开才联网",
    "default_time": "手动",
    "api": {"feed": load, "refresh": refresh},
}
