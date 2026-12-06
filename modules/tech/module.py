"""科技热点：四家热搜里的科技条目 + 国产厂商模型动态 + AI 动态。

GitHub 日 / 周 / 月涨星榜仍在这里一并抓（代理、兜底、翻译、缓存都在这一处），
但展示拆到了 modules/github —— 那个模块只做切片，不重复联网。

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

# 国产厂商动态：模型走 Hugging Face 模型库。
# 实测 2026-12-06：官方 huggingface.co 要代理；国内镜像 hf-mirror.com 直连就通，
# 而且是公开只读接口，不用注册、不用 key、不花钱。先试镜像，镜像挂了再走官方（带代理）。
HF_MIRROR = "https://hf-mirror.com/api/models"
HF_OFFICIAL = "https://huggingface.co/api/models"
# WorkBuddy 官方更新日志（公开页面，直连可读，能解析出版本号 + 日期）
WB_CHANGELOG = "https://www.workbuddy.cn/docs/workbuddy/Changelog"

# 显示名 / Hugging Face 组织账号。
# 豆包本体不开源（只在火山引擎走 API），模型仓库里查不到「Doubao」这个名字；
# 它的底座能力发布落在字节 Seed 团队的开源账号上，所以这两家并在一条看。
# 实测：豆包官网、豆包 PC 下载页、字节 Seed 官网全是前端渲染，
# 网页源码里既没有版本号也没有发布记录，爬不到；App Store 的版本号不算能力发布，不采。
VENDORS = [
    ("DeepSeek", "deepseek-ai"),
    ("千问 Qwen", "Qwen"),
    ("Kimi", "moonshotai"),
    ("豆包 · 字节 Seed", "ByteDance-Seed"),
    ("智谱 GLM", "zai-org"),
    ("MiniMax", "MiniMaxAI"),
    ("腾讯混元", "tencent"),
]
# 全球趋势榜里认这些账号算国产（含几家没单列的：智源、阶跃、零一、上海 AI Lab 等）
CN_ORGS = {org.lower() for _, org in VENDORS} | {
    "baai", "shanghai-ai-lab", "inclusionai", "stepfun-ai", "01-ai", "internlm",
    "modelscope", "opengvlab", "idea-research", "rednote-hilab", "sensenova",
}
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

# 热搜榜四家（2026-12-06 全部实测：直连 JSON，不用登录、不用签名）
# 知乎要登录（401），公众号没有公开接口，都没收进来
DOUYIN = ("https://www.douyin.com/aweme/v1/web/hot/search/list/"
          "?device_platform=webapp&aid=6383&channel=channel_pc_web&detail_list=1")
WEIBO = "https://weibo.com/ajax/side/hotSearch"
TOUTIAO = "https://www.toutiao.com/hot-event/hot-board/?origin=toutiao_pc"
BAIDU = "https://top.baidu.com/board?tab=realtime"
HOT_SOURCES = ("微博", "抖音", "头条", "百度")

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

# 股市 / 财经词表（热搜里筛，跟科技共用同一批条目）
# 只收「硬信号」：涨停、收盘、股价、财报、IPO、降准降息、汇率、金价……
# 故意不收「大涨」「大跌」「指数」「上市」「黄金」——
# 「蔬菜价格大涨」「新车上市」「幸福指数」「黄金周」全会被误判成股市新闻。
# 同时命中股市和科技的条目归股市（英伟达财报是财经新闻，不是科技新闻），只出现一次。
MARKET_WORDS = ("股市", "a股", "港股", "美股", "b股", "h股",
                "上证", "深证", "沪指", "深成指", "创业板", "科创板", "北交所",
                "恒生指数", "恒指", "纳斯达克", "纳指", "道指", "标普",
                "涨停", "跌停", "收盘", "开盘", "股价", "股票", "券商", "基金",
                "市值", "财报", "业绩预告", "分红", "回购", "减持", "增持", "停牌",
                "ipo", "打新", "上市首日", "挂牌上市", "退市", "并购", "重组",
                "牛市", "熊市", "北向资金", "主力资金", "成交额", "两市",
                "降准", "降息", "加息", "美联储", "国债", "债券", "汇率",
                "金价", "油价", "大宗商品", "比特币", "加密货币", "虚拟货币",
                "存款利率", "房贷利率", "通胀", "cpi", "ppi")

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


def _is_market_word(word: str) -> bool:
    """股市词先判：一条同时像科技又像股市的，归股市（财报、芯片股涨停都是财经新闻）。"""
    low = (word or "").lower()
    return any(w in low for w in MARKET_WORDS)


# ---------------------------------------------------------------- 热搜（四家合并）
_CN_RUN = re.compile(r"[\u4e00-\u9fa5]+")
_EN_RUN = re.compile(r"[a-z0-9]+")


def _hot_tokens(text: str) -> set:
    """切词：中文切 2 字滑窗，英文数字整词不切。

    英文名千万别切碎 —— 试过按字切，「deepseek 发布新模型」和「deepseek 宕机」
    会共享一堆 de/ee/ep，被误判成同一件事。整词处理后就只剩 1 个交集，能拦住。
    """
    low = (text or "").lower()
    out = set(_EN_RUN.findall(low))
    for seg in _CN_RUN.findall(low):
        if len(seg) == 1:
            out.add(seg)
        else:
            out.update(seg[i:i + 2] for i in range(len(seg) - 1))
    return out


def _hot_same(a: str, b: str) -> bool:
    """两平台标题说的是不是同一件事。

    17 个构造用例实测全对（含体育/航天/车祸这类跨平台改写）。
    阈值故意分两档：交集多时放宽覆盖率，交集刚够 3 就要求更严 ——
    「特斯拉智驾翻车」vs「特斯拉降价」只有 2 个交集，靠这个挡住。
    """
    A, B = _hot_tokens(a), _hot_tokens(b)
    if not A or not B:
        return False
    inter = len(A & B)
    if inter < 3:
        return False
    sc = inter / min(len(A), len(B))
    return sc >= 0.45 if inter >= 4 else sc >= 0.6


def _hot_one(name: str) -> dict:
    """抓一家榜，返回 {items, total, error, top}（items 已按科技词筛过）。"""
    items, rows, error = [], [], ""
    try:
        if name == "微博":
            data = json.loads(_get(WEIBO, timeout=15, headers={"Referer": "https://weibo.com/"}))
            raw = (data.get("data") or {}).get("realtime") or []
            for r in raw:
                w = (r.get("word") or "").strip()
                rows.append(w)
                items.append({"source": name, "word": w[:80],
                              "hot": int(r.get("num") or 0),
                              "rank": int(r.get("realpos") or r.get("rank") or 0) + 1,
                              "url": "https://s.weibo.com/weibo?q=" + urllib.parse.quote(w)})
        elif name == "抖音":
            data = json.loads(_get(DOUYIN, timeout=15,
                                   headers={"Referer": "https://www.douyin.com/"}))
            for r in (data.get("data") or {}).get("word_list") or []:
                w = (r.get("word") or "").strip()
                rows.append(w)
                items.append({"source": name, "word": w[:80],
                              "hot": int(r.get("hot_value") or 0),
                              "rank": int(r.get("position") or 0),
                              "url": "https://www.douyin.com/search/" + urllib.parse.quote(w)})
        elif name == "头条":
            data = json.loads(_get(TOUTIAO, timeout=15,
                                   headers={"Referer": "https://www.toutiao.com/"}))
            for i, r in enumerate(data.get("data") or [], 1):
                w = (r.get("Title") or "").strip()
                rows.append(w)
                items.append({"source": name, "word": w[:80],
                              "hot": int(r.get("HotValue") or 0), "rank": i,
                              "url": "https://www.toutiao.com/trending/%s/"
                                     % (r.get("ClusterIdStr") or "")})
        else:   # 百度：整份榜单嵌在 <!--s-data:...--> 注释里
            html = _get(BAIDU, timeout=15,
                        headers={"Referer": "https://top.baidu.com/"}).decode("utf-8", "ignore")
            hit = re.search(r"<!--s-data:(.*?)-->", html, re.S)
            if not hit:
                raise ValueError("百度页面结构变了，没找到内嵌数据")
            cards = (json.loads(hit.group(1)).get("data") or {}).get("cards") or []
            for i, r in enumerate((cards[0].get("content") if cards else None) or [], 1):
                w = (r.get("word") or "").strip()
                rows.append(w)
                items.append({"source": name, "word": w[:80],
                              "hot": int(r.get("hotScore") or 0), "rank": i,
                              "url": r.get("rawUrl") or r.get("url") or ""})
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, KeyError) as exc:
        return {"items": [], "market": [], "total": 0,
                "error": f"{name}热搜没取到：{type(exc).__name__}", "top": []}

    # 股市优先：同时命中两张词表的归股市，科技列表里不再重复出现
    market = [x for x in items if x["word"] and _is_market_word(x["word"])]
    tech = [x for x in items
            if x["word"] and _is_tech_word(x["word"]) and not _is_market_word(x["word"])]
    # 该榜榜首（明说不是科技），科技条目为 0 时给个参照，免得以为程序坏了
    top = [{"source": name, "word": x["word"][:60], "hot": x["hot"], "rank": x["rank"]}
           for x in [y for y in items if y["word"]][:1]]
    return {"items": tech, "market": market,
            "total": len([r for r in rows if r]), "error": "", "top": top}


def _merge_groups(rows: list[dict]) -> list[dict]:
    """跨平台归并同一件事，再排序。

    保留每一条（一条不删），只做排序和标注：≥2 家同时上榜的排最前（那才是真热点），
    页面上高亮 + 注明是哪几家。同一家榜里的两条独立条目永不合并。
    """
    groups: list[dict] = []
    for name in HOT_SOURCES:
        part = sorted([x for x in rows if x["source"] == name], key=lambda x: (x["rank"] or 99))
        for it in part:
            for g in groups:
                if it["source"] in g["sources"]:
                    continue          # 同一家榜内不合并（一个榜里两条独立条目）
                if _hot_same(g["word"], it["word"]):
                    g["items"].append(it)
                    g["sources"].add(it["source"])
                    # 主标题取排位更靠前的那条的写法
                    if (it["rank"] or 99) < (g["rank"] or 99):
                        g["word"], g["rank"], g["url"], g["hot"] = (
                            it["word"], it["rank"], it["url"], it["hot"])
                    g["hot"] = max(g["hot"], it["hot"])
                    break
            else:
                groups.append({"word": it["word"], "rank": it["rank"], "hot": it["hot"],
                               "url": it["url"], "sources": {it["source"]}, "items": [it]})

    for g in groups:
        g["n"] = len(g["sources"])
        # 平台按固定顺序显示，不看插入顺序
        g["sources"] = [s for s in HOT_SOURCES if s in g["sources"]]
        g["multi"] = g["n"] >= 2
        # 组内每条各自的排位，页面可以展开看「在这家榜排第几」
        g["rows"] = [{"source": x["source"], "word": x["word"],
                      "rank": x["rank"], "hot": x["hot"]} for x in g["items"]]
    groups.sort(key=lambda g: (-g["n"], g["rank"] or 99))
    return groups


def _hot_all() -> dict:
    """四家一起抓，科技和股市各合并一份、各排一次序。"""
    got: dict = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        for name, res in zip(HOT_SOURCES, pool.map(_hot_one, HOT_SOURCES)):
            got[name] = res

    errors = [r["error"] for r in got.values() if r.get("error")]
    total = sum(r.get("total") or 0 for r in got.values())
    tops = []
    for name in HOT_SOURCES:
        tops.extend((got[name].get("top") or [])[:1])

    tech_rows, market_rows = [], []
    for name in HOT_SOURCES:
        tech_rows.extend(got[name].get("items") or [])
        market_rows.extend(got[name].get("market") or [])

    return {"items": _merge_groups(tech_rows),
            "market": _merge_groups(market_rows),
            "total": total, "error": "；".join(errors), "top": tops,
            "failed": [r["error"] for r in got.values() if r.get("error")]}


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


# ---------------------------------------------------------------- 国产厂商动态
def _num_cn(n: int) -> str:
    """下载量这种数字要大白话：54 万比 538922 好读。"""
    n = int(n or 0)
    if n >= 100_000_000:
        return f"{n / 100_000_000:.1f} 亿"
    if n >= 10_000:
        return f"{n / 10_000:.1f} 万"
    return str(n)


def _hf_models(query: str) -> tuple[list[dict], str]:
    """先国内镜像（直连），镜像不行再官方（要代理）。返回 (模型列表, 实际用的站点)。

    链接要跟着实际来源走：镜像通了点镜像，镜像挂了点官方，别给一个打不开的地址。
    """
    for base, px in ((HF_MIRROR, None), (HF_OFFICIAL, _known_proxy())):
        try:
            data = json.loads(_get(f"{base}?{query}", timeout=15, proxy=px))
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            continue
        if isinstance(data, list) and data:
            return data, base.split("/api/")[0]
    return [], ""


def _day_of(model: dict, key: str) -> date:
    try:
        return date.fromisoformat(str(model.get(key) or "")[:10])
    except ValueError:
        return date(1970, 1, 1)


def _vendor_latest(display: str, org: str) -> dict:
    """这家厂商最近一次「有分量」的能力发布（开源模型这一侧）。

    排序踩过的两个坑（2026-12-06 实测）：
    1. 只按 lastModified 取最新 —— 会抓到 0 下载、1 个赞的实验仓库
       （tencent/WeMM-Decision-35B-A3B 就是当天新建、无人问津），当成「腾讯刚发大模型」是误报。
    2. 只按 likes 排 —— 会永远显示半年前的老模型，看不到最近动作。
    所以先过热门槛（30 赞或 2000 下载），再在达标的里面取最新。
    一家全是冷门仓库时退回最新那个，并标 minor，页面上会注明是「小仓库」。
    """
    rows, site = _hf_models(f"author={urllib.parse.quote(org)}&sort=lastModified&direction=-1&limit=60")
    if not rows:
        return {"name": display, "org": org, "missing": True}
    good = [m for m in rows
            if (m.get("likes") or 0) >= 30 or (m.get("downloads") or 0) >= 2000]
    minor = not good
    top = max(good or rows, key=lambda m: _day_of(m, "lastModified"))
    created, modified = _day_of(top, "createdAt"), _day_of(top, "lastModified")
    # 建完没再动过 → 刚发的新模型；建了又改 → 更新已有模型
    fresh = (modified - created).days <= 7
    mid = str(top.get("id") or "")
    return {
        "name": display,
        "org": org,
        "missing": False,
        "primary": "model",
        "title": mid.split("/")[-1],
        "full": mid,
        "date": modified.isoformat(),
        "created": created.isoformat(),
        "fresh": fresh,
        "minor": minor,
        "kind": "发布新模型" if fresh else "更新模型",
        "downloads": int(top.get("downloads") or 0),
        "likes": int(top.get("likes") or 0),
        "url": f"{site}/{mid}" if mid else "",
    }


def _workbuddy_latest() -> dict:
    """WorkBuddy 没有模型仓库，走官方更新日志页面。"""
    base = {"name": "WorkBuddy", "org": "workbuddy", "kind": "产品更新"}
    try:
        page = _get(WB_CHANGELOG, timeout=20, proxy=_known_proxy()).decode("utf-8", "ignore")
    except (urllib.error.URLError, TimeoutError, OSError):
        return {**base, "missing": True}
    hits = re.findall(r"(\d+\.\d+\.\d+)\s*版本发布[^\d]{0,40}(\d{4}-\d{2}-\d{2})", page)
    if not hits:
        return {**base, "missing": True}
    ver, day = max(hits, key=lambda x: x[1])
    return {
        **base,
        "missing": False,
        "primary": "product",
        "title": f"{ver} 版本发布",
        "full": "",
        "date": day,
        "created": day,
        "fresh": True,
        "minor": False,
        "downloads": 0,
        "likes": 0,
        "url": WB_CHANGELOG,
    }


def _cn_on_trending(limit: int = 6, scan: int = 60) -> list[dict]:
    """全球趋势榜里挑出国产模型，看咱们排在世界第几。"""
    rows, site = _hf_models(f"sort=trendingScore&direction=-1&limit={scan}")
    out = []
    for rank, m in enumerate(rows, 1):
        mid = str(m.get("id") or "")
        if mid.split("/")[0].lower() not in CN_ORGS:
            continue
        out.append({
            "rank": rank,
            "name": mid,
            "likes": int(m.get("likes") or 0),
            "url": f"{site}/{mid}" if mid else "",
        })
        if len(out) >= limit:
            break
    return out


def _days_since(day: str) -> int | None:
    try:
        return (date.today() - date.fromisoformat(day)).days
    except (TypeError, ValueError):
        return None


def _rel(n: int | None) -> str:
    if n is None:
        return ""
    return "今天" if n <= 0 else f"{n} 天前"


def _vendors() -> tuple[list[dict], int]:
    """七家一起查，顺带算「几天前」。"""
    rows: list[dict] = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        futs: dict = {}
        for disp, org in VENDORS:
            futs[pool.submit(_vendor_latest, disp, org)] = disp
        futs[pool.submit(_workbuddy_latest)] = "WorkBuddy"
        for fut in list(futs):
            try:
                rows.append(fut.result())
            except Exception:  # noqa: BLE001
                rows.append({"name": futs[fut], "missing": True})

    for r in rows:
        if r.get("missing"):
            r["days"], r["ago"], r["stale"] = None, "没取到", False
            continue
        n = _days_since(r.get("date") or "")
        r["days"], r["ago"] = n, _rel(n)
        r["stale"] = bool(n is not None and n >= 30)   # 满一个月没动静，整行变淡
    alive = len([r for r in rows if not r.get("missing") and (r.get("days") if r.get("days") is not None else 99) <= 7])
    return rows, alive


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
    # 旧缓存的热搜是单平台老结构（只有 word/hot/rank/url），补成新结构免得页面错乱；
    # 股市那块是后来加的，老缓存里干脆没有，补空列表
    for key in ("hot", "market"):
        for g in data.get(key) or []:
            if "sources" not in g:
                g["sources"] = ["抖音"]
                g["n"], g["multi"] = 1, False
                g["rows"] = [{"source": "抖音", "word": g.get("word"), "rank": g.get("rank"),
                              "hot": g.get("hot")}]
        if key not in data:
            data[key] = []
    data.setdefault("hot_sources", list(HOT_SOURCES))
    data.setdefault("hot_failed", [])
    # 「几天前」按今天重算：缓存里存的是抓取当天算的，隔天再看就不准了
    for v in data.get("vendors") or []:
        if v.get("missing") or not v.get("date"):
            v["days"], v["ago"], v["stale"] = None, v.get("ago") or "没取到", False
            continue
        n = _days_since(v["date"])
        v["days"], v["ago"] = n, _rel(n)
        v["stale"] = bool(n is not None and n >= 30)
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
                "market": [], "daily": [], "weekly": [], "monthly": [], "news": [],
                "vendors": [], "vendors_alive": 0, "cn_trending": [],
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

    # 热搜：四家合并。时效性最强，抓不到就空着，绝不沿用昨天的（会误导成今天的热点）
    hot = {"items": [], "market": [], "total": 0, "error": "", "top": [], "failed": []}
    try:
        hot = _hot_all()
    except Exception as exc:  # noqa: BLE001
        hot = {"items": [], "market": [], "total": 0, "top": [], "failed": [],
               "error": f"热搜没取到：{type(exc).__name__}"}
    if hot.get("error"):
        errors.append(hot["error"])

    # 国产厂商动态：模型看 Hugging Face 镜像（免费、直连），WorkBuddy 看官方日志
    vendors: list[dict] = []
    alive = 0
    cn_trending: list[dict] = []
    try:
        vendors, alive = _vendors()
    except Exception as exc:  # noqa: BLE001
        errors.append(f"国产厂商动态没抓成：{type(exc).__name__}")
    if vendors and all(r.get("missing") for r in vendors):
        errors.append("国产厂商动态一条都没取到（镜像和官方都不通）")
    try:
        cn_trending = _cn_on_trending()
    except Exception as exc:  # noqa: BLE001
        errors.append(f"全球趋势榜没抓成：{type(exc).__name__}")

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
    if (not vendors or all(r.get("missing") for r in vendors)) and (old.get("vendors") or []):
        vendors, alive = old["vendors"], old.get("vendors_alive") or 0
    if not cn_trending and (old.get("cn_trending") or []):
        cn_trending = old["cn_trending"]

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
        "hot_failed": hot.get("failed") or [],
        "hot_sources": list(HOT_SOURCES),
        "market": hot.get("market") or [],
        "daily": daily,
        "weekly": weekly,
        "monthly": monthly,
        "news": news,
        "vendors": vendors,
        "vendors_alive": alive,
        "cn_trending": cn_trending,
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
        f"抓好了：热搜 {len(hot['items'])} 条"
        f"（{len([g for g in hot['items'] if g.get('multi')])} 条多平台同榜）"
        f" · 股市 {len(hot.get('market') or [])} 条"
        f" · 厂商 {alive}/{len(vendors)} 家近 7 天有动作"
        f" · 日 {len(daily)} · 周 {len(weekly)}"
        f" · 月 {len(monthly)} · 资讯 {len(news)}"
        f"（{how}）"
        + ("；中文翻译额度今天用完了，先看英文，明天自动恢复" if quota_out else "")
        + (f"；{errors[0]}" if errors else "")
    )
    return payload_out


MODULE = {
    "name": "tech",
    "title": "科技热点",
    "desc": "微博 / 抖音 / 头条 / 百度四家热搜里的科技条目与股市条目（2 家以上同榜排前并高亮）+ 国产厂商模型动态 + AI 动态；点开才联网",
    "default_time": "手动",
    "api": {"feed": load, "refresh": refresh},
}
