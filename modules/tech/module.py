"""科技情报：GitHub 日 / 周 / 月热门项目 + AI 动态，中英文对照。

只在用户点「抓取最新」时联网（POST /api/tech/refresh），结果落
data/tech/cache.json；页面读缓存，不重复打接口。

热门榜用官方网页 https://github.com/trending?since=daily|weekly|monthly：
官方没有 Trending 的 JSON 接口，只能解析这个页面，但它给的正是「周期涨星数」，
比按「新建时间 + 总星」猜要准得多 —— 老项目今天突然爆火也能看见。

网络前提（2026-12-06 本机实测）：
    github.com 主站直连不通（TLS 被阻断，21 秒超时），api.github.com 反而通。
    所以要自动探本地代理：已知端口 → 常见端口 → 直连，探到哪个用哪个并记住。
    代理全不通时回退到 GitHub Search API（老方案，口径是「最近 N 天新建」）。

数据来源：
    github.com/trending              日 / 周 / 月热门（首选）
    GitHub Search API                兜底（trending 不通时）
    量子位 / 爱范儿 / 钛媒体 / 雷峰网 / InfoQ / IT之家   AI 动态（中文，直连）
    TechCrunch / The Verge / OpenAI News / Hacker News    AI 动态（英文，有代理就走代理）
    翻译 MyMemory 免费接口：匿名有每日额度，用尽时只显示英文，页面如实提示，不假装翻过

已知边界（不臆测）：
    trending 页面是 HTML，GitHub 改版就得改正则 —— 这是爬网页的固有代价。
    API 兜底方案只能给「最近 N 天新建」，漏掉老项目爆火，页面会如实标明走了兜底。
"""
from __future__ import annotations

import html
import http.client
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
PROXY_STATE = DATA / "proxy-state.json"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")
TRENDING = "https://github.com/trending?since={}"
GITHUB_SEARCH = "https://api.github.com/search/repositories"
MYMEMORY = "https://api.mymemory.translated.net/get"
# 翻译接口明说「今天免费额度用完了」时才返回这个哨兵，别拿普通失败当额度用尽
QUOTA_FLAG = "\x00quota"

# 本机常见代理端口，按命中概率排；Clash Verge 默认混合端口 7897
PROXIES = ("http://127.0.0.1:7897", "http://127.0.0.1:7890",
           "http://127.0.0.1:10809", "http://127.0.0.1:1080")

# 源：名称 / 地址 / 是否只留 AI 相关 / 是否中文
# 2026-12-06 实测后瘦身：砍掉 IT之家 / 爱范儿 / 钛媒体 / 雷峰网（泛科技，靠标题含「AI」硬筛，
# 混进「英伟达驱动黑屏」这类），换成官方一手 + AI 垂直。新智元实测可直连。
SOURCES = [
    ("量子位", "https://www.qbitai.com/feed", False, True),
    ("新智元", "https://www.aiera.com.cn/feed", True, True),
    ("Google DeepMind", "https://deepmind.google/blog/rss.xml", False, False),
    ("Hugging Face", "https://huggingface.co/blog/feed.xml", False, False),
    ("OpenAI", "https://openai.com/news/rss.xml", False, False),
    ("The Decoder", "https://the-decoder.com/feed/", False, False),
    ("TechCrunch AI", "https://techcrunch.com/category/artificial-intelligence/feed/", False, False),
    ("The Verge AI", "https://www.theverge.com/rss/ai-artificial-intelligence/index.xml", False, False),
    ("Ars Technica AI", "https://arstechnica.com/ai/feed/", False, False),
    # 实测：hnrss 能按「AI 关键词 + 100 分」直接筛，比 algolia 首页 + 标题过滤干净
    ("Hacker News", "https://hnrss.org/newest?q=AI&points=100", True, False),
]

# 抖音热搜（实测直连 JSON，不用签名、不用登录）
DOUYIN = ("https://www.douyin.com/aweme/v1/web/hot/search/list/"
          "?device_platform=webapp&aid=6383&channel=channel_pc_web&detail_list=1")

# 科技词表：宁可宽一点（热搜里科技本来就稀薄），靠 NOT_TECH 挡掉跑偏的
TECH_WORDS = ("ai", "人工智能", "大模型", "算力", "芯片", "半导体", "光刻", "数据中心",
              "显卡", "英伟达", "高通", "联发科", "台积电", "华为", "苹果", "小米", "荣耀",
              "oppo", "vivo", "一加", "红米", "三星", "手机", "新机", "发布会", "鸿蒙",
              "安卓", "ios", "系统更新", "折叠屏", "特斯拉", "马斯克", "比亚迪", "蔚来",
              "理想", "小鹏", "问界", "智驾", "自动驾驶", "新能源", "电池", "充电", "机器人",
              "机器狗", "人形机器人", "无人机", "航天", "火箭", "卫星", "空间站", "神舟",
              "嫦娥", "星舰", "spacex", "量子", "5g", "6g", "deepseek", "chatgpt", "openai",
              "gemini", "claude", "豆包", "通义", "文心", "kimi", "开源", "程序员", "黑客",
              "数据泄露", "隐私", "区块链", "元宇宙", "折叠", "游戏主机", "switch", "ps5",
              "xbox", "显卡", "爆雷", "芯片")

# 命中了科技词但其实不是科技新闻的（实测「马斯克声援游行」「无人机袭击」都会混进来）
NOT_TECH = ("游行", "抗议", "声援", "袭击", "战争", "导弹", "坠机", "车祸", "火灾",
            "地震", "暴雨", "台风", "选举", "总统", "外交", "遇难", "身亡", "事故")

AI_WORDS = ("ai", "人工智能", "大模型", "模型", "智能体", "agent", "llm", "openai", "deepseek",
            "英伟达", "nvidia", "算力", "机器学习", "深度学习", "chatgpt", "gemini", "claude",
            "生成式", "多模态", "机器人", "推理", "芯片", "gpt", "训练", "开源模型", "agi")

# 实测混进榜里的空壳：外挂、破解、纯营销页
JUNK_WORDS = ("executor", "crack", "keygen", "spoofer", "cheat", "hwid", "aimbot", "mod menu",
              "autofarm", "external menu", "fps booster", "roblox", "autocad", "microsoft project",
              "portable windows", "external overlay", "game script", "bypass", "activator",
              "nsfw", "uncensored", "porn", "onlyfans",
              "free ai api", "free api key", "free ai key", "unlimited free", "免费 api",
              "gta 6", "gta6",
              "免费", "破解", "辅助", "加速器", "去广告", "不限速下载")

BLOCK = re.compile(r"<(item|entry)\b[^>]*>(.*?)</\1>", re.S | re.I)
CJK = re.compile(r"[\u4e00-\u9fff]")

# trending 页面结构（2026-12-06 实测：11/15/17 条，字段 0 缺失）
BOX = re.compile(r'<article class="Box-row">(.*?)</article>', re.S)
H2 = re.compile(r"<h2[^>]*>(.*?)</h2>", re.S)
SLUG = re.compile(r'href="(/[^"/]+/[^"/?#]+)"')
DESC = re.compile(r'<p class="col-9[^"]*"[^>]*>(.*?)</p>', re.S)
GAIN = re.compile(r"([\d,]+)\s*stars?\s*(today|this week|this month)")
LANG = re.compile(r'itemprop="programmingLanguage">([^<]+)<')
TAG = re.compile(r"<[^>]+>")


def _has_cjk(text: str) -> bool:
    """描述本来就是中文的（如国内项目），不用翻，直接当译文用。"""
    return bool(CJK.search(text or ""))


def _num(s: str) -> int:
    return int(re.sub(r"[^\d]", "", s)) if s and re.search(r"\d", s) else 0


# ---------------------------------------------------------------- 网络小工具
def _opener(proxy: str | None):
    """proxy=None 表示不走代理（直连）；否则走指定代理。"""
    if proxy:
        return urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _get(url: str, timeout: int = 15, headers: dict | None = None,
         proxy: str | None = None) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
    try:
        with _opener(proxy).open(req, timeout=timeout) as resp:
            return resp.read()
    except http.client.IncompleteRead as exc:
        # 实测坑：GitHub trending 的周榜/月榜页面（60 万字节）常在中途断流，
        # 但仓库列表在断点之前就已经收完，丢掉整页太亏 —— 用已读部分继续解析。
        if exc.partial:
            return exc.partial
        raise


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


# ---------------------------------------------------------------- 代理探测
def _known_proxy() -> str | None:
    """上次探通的代理记在这里，省得每次刷新都重新探一遍。"""
    if not PROXY_STATE.exists():
        return None
    try:
        state = json.loads(PROXY_STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return state.get("proxy") or None


def _save_proxy(proxy: str | None) -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    try:
        PROXY_STATE.write_text(json.dumps(
            {"proxy": proxy or "", "probed_at": datetime.now().strftime("%Y-%m-%d %H:%M")},
            ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def _candidates() -> list[str | None]:
    """已知代理优先，其次常见端口，最后直连。"""
    known = _known_proxy()
    out: list[str | None] = [known] if known else []
    out += [p for p in PROXIES if p != known]
    out.append(None)
    return out


# ---------------------------------------------------------------- GitHub Trending
def _parse_trending(page: str) -> list[dict]:
    """解析 trending 页面。星数在 SVG 图标之后，得先取整个链接块再剥标签。"""
    rows = []
    for block in BOX.findall(page):
        h2 = H2.search(block)
        slug = SLUG.search(h2.group(1)) if h2 else None
        name = slug.group(1).strip("/") if slug else ""
        if not name or name.count("/") != 1:
            continue
        d = DESC.search(block)
        desc = re.sub(r"\s+", " ", TAG.sub(" ", d.group(1))).strip() if d else ""
        desc = html.unescape(desc)
        gain = GAIN.search(block)
        lang = LANG.search(block)

        def linked(tail: str) -> int:
            m = re.search(rf'<a[^>]+href="/{re.escape(name)}/{tail}"[^>]*>(.*?)</a>',
                          block, re.S)
            return _num(TAG.sub(" ", m.group(1))) if m else 0

        rows.append({
            "name": name,
            "url": f"https://github.com/{name}",
            "desc": desc[:200],
            "lang": lang.group(1).strip() if lang else "",
            "stars": linked("stargazers"),
            "forks": linked("forks"),
            "gain": _num(gain.group(1)) if gain else 0,
            "gain_unit": gain.group(2) if gain else "",
            "created": "",
            "ago": "",
        })
    return rows


def _trending_page(since: str, proxy: str | None, timeout: int = 25) -> list[dict]:
    page = _get(TRENDING.format(since), timeout=timeout,
                headers={"Accept": "text/html"}, proxy=proxy)
    return _parse_trending(page.decode("utf-8", "ignore"))


def _pick_proxy() -> tuple[list[dict], str | None]:
    """探一个能打开 trending 的通道，顺带把日榜数据带回来（不白跑一趟）。"""
    def probe(px: str | None):
        try:
            return _trending_page("daily", px), px
        except Exception:  # noqa: BLE001
            return [], px

    cands = _candidates()
    with ThreadPoolExecutor(max_workers=len(cands)) as pool:
        for rows, px in pool.map(probe, cands):
            if rows and len(rows) >= 3:
                return rows, px
    return [], None


def _trending_all() -> tuple[dict, str | None, list[str]]:
    """日 / 周 / 月三榜。返回 (三榜数据, 用的代理, 说明列表)。"""
    errors: list[str] = []
    daily, proxy = _pick_proxy()
    if not daily:
        errors.append("trending 页面打不开：代理没开、或者 GitHub 主站被拦了")
        return {}, None, errors
    _save_proxy(proxy)

    out = {"daily": daily}
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_week = pool.submit(_trending_page, "weekly", proxy)
        f_month = pool.submit(_trending_page, "monthly", proxy)
        for key, fut in (("weekly", f_week), ("monthly", f_month)):
            try:
                out[key] = fut.result()
            except Exception as exc:  # noqa: BLE001
                out[key] = []
                errors.append(f"{key} 榜没抓成：{type(exc).__name__}")
    return out, proxy, errors


def _is_junk(repo: dict) -> bool:
    """实测教训：24 小时窗口里凑数的大多是空壳仓库。

    走 trending 时榜单本身已按涨星筛过，只拦明显的外挂/破解/营销词；
    描述为空但榜上有名的（如 andrewyng/openworker）是真项目，不砍。
    """
    desc = (repo.get("desc") or "").lower()
    return any(w in desc for w in JUNK_WORDS)


# ---------------------------------------------------------------- GitHub API（兜底）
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
            "gain": 0,
            "gain_unit": "",
            "created": (it.get("created_at") or "")[:10],
        })
    return out


def _api_junk(repo: dict) -> bool:
    """兜底方案用的严筛：没有 trending 的涨星背书，按空壳特征砍。

    实测：光查描述不够 —— `GTA-Vl-Port-PC/.github`（713★，描述不提 GTA）、
    `gamingwithhomie/larp` 这类能混进「新建 + 星数」排序里，所以名字也一起查，
    以 `.github` 结尾的是组织配置仓库，不是项目。
    """
    name = (repo.get("name") or "").lower()
    blob = f"{name} {repo.get('desc') or ''}".lower()
    if any(w in blob for w in JUNK_WORDS):
        return True
    if name.endswith(".github") or name.endswith("/.github"):
        return True
    if repo["stars"] < 30:
        return True
    if len(repo.get("desc") or "") < 15 and repo["stars"] < 500:
        return True
    if len(repo.get("desc") or "") < 140 and (repo.get("desc") or "").count(",") >= 4:
        return True
    return False


def _github_best(windows: tuple[int, ...], want: int = 10) -> tuple[list[dict], int, str]:
    """按窗口从小到大试，够数就停。查询次数要省，未登录时打太密会 403。"""
    last: list[dict] = []
    for days in windows:
        rows = [p for p in _github(days) if not _api_junk(p)]
        last = rows or last
        if len(rows) >= want:
            note = "" if days == windows[0] else f"今天新建的太少，已放宽到最近 {days} 天"
            return rows[:want], days, note
    note = f"最近 {windows[-1]} 天里质量达标的项目偏少"
    return last[:want], windows[-1], note


# ---------------------------------------------------------------- 资讯
def _one_feed(src: tuple, proxy: str | None = None) -> list[dict]:
    name, url, ai_only, cn = src
    try:
        raw = _get(url, timeout=18, proxy=None if cn else proxy)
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


def _is_tech_word(word: str) -> bool:
    low = (word or "").lower()
    if any(w in low for w in NOT_TECH):
        return False
    return any(w in low for w in TECH_WORDS)


def _douyin_hot(limit: int = 8) -> dict:
    """抖音热搜里的科技条目。

    榜单没有分类字段（word_type 全是 1），只能按词表筛。科技条目少是常态 ——
    热搜反映大众关注度，娱乐体育社会才是大头，所以空就如实说空，不凑。
    """
    try:
        raw = _get(DOUYIN, timeout=15, headers={"Referer": "https://www.douyin.com/"})
        data = json.loads(raw)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        return {"items": [], "total": 0, "top": [],
                "error": f"抖音热搜没取到：{type(exc).__name__}"}

    rows = (data.get("data") or {}).get("word_list") or []
    items = []
    for r in rows:
        word = (r.get("word") or "").strip()
        if not word or not _is_tech_word(word):
            continue
        items.append({
            "word": word[:80],
            "hot": int(r.get("hot_value") or 0),
            "rank": int(r.get("position") or 0),
            "url": "https://www.douyin.com/search/" + urllib.parse.quote(word),
        })
    items.sort(key=lambda x: -x["hot"])
    # 科技条目为 0 时页面不能空着 —— 附上榜单最热的几条（明说不是科技），
    # 让人一眼知道「今天确实没什么科技热点」，而不是以为程序坏了
    top = [{"word": (r.get("word") or "")[:60], "hot": int(r.get("hot_value") or 0),
            "rank": int(r.get("position") or 0), "url": ""} for r in rows[:3]]
    return {"items": items[:limit], "total": len(rows), "error": "", "top": top}


def _news(limit: int = 16, proxy: str | None = None) -> list[dict]:
    rows: list[dict] = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        for got in pool.map(lambda s: _one_feed(s, proxy), SOURCES):
            rows.extend(got)
    seen, uniq = set(), []
    for r in rows:
        key = r["title"].lower()
        if key in seen:
            continue
        seen.add(key)
        uniq.append(r)
    uniq.sort(key=lambda r: r.get("time") or "", reverse=True)

    # 瘦身后中文源只剩量子位/新智元，英文源有七个，配额跟着倒过来
    cn = [r for r in uniq if r.get("cn")]
    en = [r for r in uniq if not r.get("cn")]
    picked = cn[:6] + en[:9]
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
    """返回译文；翻不出来返回空串；接口明说当天额度用尽时返回 QUOTA_FLAG。

    两个实测坑：
    1. de 参数必须是合法邮箱格式（de=workbench@local 会被 403 INVALID EMAIL PROVIDED 直接拒掉）。
    2. 翻译必须直连，不能走代理：MyMemory 匿名额度按出口 IP 算，代理节点早被别人用爆，
       实测同一个请求直连 200、走代理 429。所以这里固定 proxy=None。
    """
    text = (text or "").strip()
    if not text:
        return ""
    brief = text[:420]
    url = (f"{MYMEMORY}?q={urllib.parse.quote(brief)}&langpair=en%7Czh-CN"
           f"&de=workbench%40example.com")
    try:
        data = json.loads(_get(url, timeout=20, proxy=None))
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return ""
    if data.get("responseStatus") not in (200, "200"):
        blob = json.dumps(data).upper()
        return QUOTA_FLAG if ("QUOTA" in blob or "FREE TRANSLATION" in blob) else ""
    out = ((data.get("responseData") or {}).get("translatedText") or "").strip()
    if out and ("QUOTA" in out.upper() or "USED ALL AVAILABLE" in out.upper()):
        return QUOTA_FLAG
    if not out or "MYMEMORY WARNING" in out.upper() or out.upper() == brief.upper():
        return ""
    return html.unescape(out)


def _translate_many(texts: list[str], cap: int = 24) -> tuple[dict, bool]:
    """返回 (翻译表, 是否额度用尽)。已翻过的直接用缓存；每天额度一次耗尽就不再空打请求。

    只在接口明确说「额度用尽」时才标 quota：以前拿「一半以上翻不出来」判定，
    结果邮箱参数写错导致全部 403，页面长期误报「额度用完」，其实一句没翻过。
    """
    cache = _load_trans()
    if _quota_spent_today():
        return cache, True
    todo = [t for t in dict.fromkeys(texts) if t and t not in cache][:cap]
    quota_out = False
    if todo:
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(_translate_one, todo))
        for src, zh in zip(todo, results):
            if zh == QUOTA_FLAG:
                quota_out = True
            elif zh:
                cache[src] = zh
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


def _fill_from_cache(data: dict) -> dict:
    """中文译文以 translate-cache 为准实时补齐：翻译是后补的（今天额度用完、
    明天恢复），缓存里存的空译文不该挡住已经翻好的条目。"""
    trans = _load_trans()
    missing = 0
    for key in ("daily", "weekly", "monthly"):
        for p in data.get(key) or []:
            desc = p.get("desc") or ""
            if not p.get("desc_zh"):
                p["desc_zh"] = desc if _has_cjk(desc) else trans.get(desc, "")
            if p.get("created"):
                p["ago"] = p.get("ago") or _ago(p["created"])
            if desc and not p["desc_zh"] and not _has_cjk(desc):
                missing += 1
    for n in data.get("news") or []:
        if not n.get("cn") and not n.get("title_zh"):
            n["title_zh"] = trans.get(n.get("title") or "", "")
        if not n.get("cn") and not n.get("title_zh"):
            missing += 1
    if data.get("translate_quota_out") and not missing:
        data["translate_quota_out"] = False
    return data


def load(cfg: dict | None = None, payload: dict | None = None) -> dict:
    """读缓存，供页面展示。没有缓存时给空壳，不联网。"""
    data: dict = {}
    if CACHE.exists():
        try:
            data = json.loads(CACHE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
    if not data:
        return {"ok": True, "empty": True, "fetched_at": "", "hot": [], "hot_total": 0,
                "daily": [], "weekly": [], "monthly": [], "news": [],
                "message": "还没抓过。点上面的「抓取最新」才会联网。"}
    data = _fill_from_cache(data)
    data["ok"] = True
    data["empty"] = False
    return data


def refresh(cfg: dict | None = None, payload: dict | None = None) -> dict:
    """联网抓一遍：trending 日/周/月榜 + AI 动态，翻译后写缓存。"""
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
    monthly: list[dict] = []
    d_note = w_note = m_note = ""
    source = "trending"
    proxy: str | None = None

    # 首选 trending 页面（口径最准：直接是周期涨星）
    try:
        boards, proxy, errs = _trending_all()
        errors += errs
        daily = boards.get("daily") or []
        weekly = boards.get("weekly") or []
        monthly = boards.get("monthly") or []
    except Exception as exc:  # noqa: BLE001
        errors.append(f"trending 抓取异常：{type(exc).__name__}")

    # 兜底：trending 拿不到就走 GitHub Search（口径退化成「最近 N 天新建」）
    if not daily and not weekly:
        source = "api"
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_daily = pool.submit(_github_best, (1, 3), 10)
            f_weekly = pool.submit(_github_best, (7, 14), 10)
            try:
                daily, _, d_note = f_daily.result()
            except Exception as exc:  # noqa: BLE001
                errors.append(str(exc) if isinstance(exc, RuntimeError)
                              else f"GitHub 日榜没抓成：{type(exc).__name__}")
            try:
                weekly, _, w_note = f_weekly.result()
            except Exception as exc:  # noqa: BLE001
                errors.append(str(exc) if isinstance(exc, RuntimeError)
                              else f"GitHub 周榜没抓成：{type(exc).__name__}")
        m_note = "本月榜只在 trending 页面有，这次没抓到"

    # 只拦外挂破解类；trending 榜单本身已按涨星筛过
    daily = [p for p in daily if not _is_junk(p)][:10]
    weekly = [p for p in weekly if not _is_junk(p)][:10]
    monthly = [p for p in monthly if not _is_junk(p)][:10]

    try:
        news = _news(16, proxy)
    except Exception as exc:  # noqa: BLE001
        news = []
        errors.append(f"资讯没抓成：{type(exc).__name__}")
    if not news:
        errors.append("资讯源一个都没返回")

    # 抖音热搜：时效性强，抓不到就空着，绝不沿用昨天的（会误导成今天的热点）
    hot = {"items": [], "total": 0, "error": "", "top": []}
    try:
        hot = _douyin_hot()
    except Exception as exc:  # noqa: BLE001
        hot = {"items": [], "total": 0, "top": [],
               "error": f"抖音热搜没取到：{type(exc).__name__}"}
    if hot.get("error"):
        errors.append(hot["error"])

    # 抓失败的那一块沿用上次结果，别把好数据覆盖成空
    old: dict = {}
    if CACHE.exists():
        try:
            old = json.loads(CACHE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            old = {}
    if not daily and (old.get("daily") or []):
        daily, d_note = old["daily"], "这次没抓到，沿用上次结果"
    if not weekly and (old.get("weekly") or []):
        weekly, w_note = old["weekly"], "这次没抓到，沿用上次结果"
    if not monthly and (old.get("monthly") or []):
        monthly, m_note = old["monthly"], "这次没抓到，沿用上次结果"
    if not news and (old.get("news") or []):
        news = old["news"]

    # 需要翻译的：三榜描述 > 英文资讯标题
    need = [p.get("desc") for p in daily + weekly + monthly if p.get("desc")]
    need += [n["title"] for n in news if not n.get("cn")]
    trans, quota_out = _translate_many([t for t in need if t])

    for p in daily + weekly + monthly:
        desc = p.get("desc") or ""
        p["desc_zh"] = desc if _has_cjk(desc) else trans.get(desc, "")
    for n in news:
        n["title_zh"] = "" if n.get("cn") else trans.get(n["title"], "")

    missing = len([p for p in daily + weekly + monthly
                   if (p.get("desc") or "") and not p["desc_zh"]
                   and not _has_cjk(p.get("desc") or "")])
    missing += len([n for n in news if not n.get("cn") and not n.get("title_zh")])
    quota_out = quota_out and missing > 0

    payload_out = {
        "fetched_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "source": source,
        "proxy": proxy or "",
        "hot": hot["items"],
        "hot_total": hot["total"],
        "hot_top": hot.get("top") or [],
        "daily": daily,
        "weekly": weekly,
        "monthly": monthly,
        "news": news,
        "daily_note": d_note,
        "weekly_note": w_note,
        "monthly_note": m_note,
        "errors": errors,
        "translate_quota_out": quota_out,
        "sources": [s[0] for s in SOURCES] + ["Hacker News"],
    }
    DATA.mkdir(parents=True, exist_ok=True)
    if daily or weekly or monthly or news:
        CACHE.write_text(json.dumps(payload_out, ensure_ascii=False, indent=1), encoding="utf-8")
    payload_out["ok"] = True
    how = "官方 trending 榜" if source == "trending" else "GitHub 接口兜底（口径是最近新建）"
    payload_out["message"] = (
        f"抓好了：热搜 {len(hot['items'])} · 日 {len(daily)} · 周 {len(weekly)}"
        f" · 月 {len(monthly)} · 资讯 {len(news)}"
        f"（{how}）"
        + ("；中文翻译额度今天用完了，先看英文，明天自动恢复" if quota_out else "")
        + (f"；{errors[0]}" if errors else "")
    )
    return payload_out


MODULE = {
    "name": "tech",
    "title": "科技情报",
    "desc": "GitHub 日 / 周 / 月热门项目 + AI 动态，中英文对照；点开才联网",
    "default_time": "手动",
    "api": {"feed": load, "refresh": refresh},
}
