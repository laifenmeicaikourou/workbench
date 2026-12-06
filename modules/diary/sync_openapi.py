"""备用写入通道：腾讯文档开放平台 OpenAPI v3。

定位分工（2026-12-06 与少爷确认）：
- 主通道 doc-mcp 走宿主会话凭据，字体/字号/缩进都完整，是主力；
- 这条通道只用开放平台的三件套（Client-Id / Access-Token / Open-Id）自主鉴权，
  不依赖任何会话，代价是**设不了字体名和字号**（官方写入接口只给加粗、颜色），
  所以只做「主通道失效时别把数据丢了」的兜底。

实测结论（都验过，不是猜的）：
- 鉴权要三个头 Access-Token / Client-Id / Open-Id；用 Authorization: Bearer 会被拒。
- 读：GET /openapi/doc/v3/{fileId}
- 写：POST /openapi/doc/v3/{fileId}:batchUpdate
- fileId 形如 300000000$xxxx，和 doc-mcp 的 DRGV... 是同一本文档的两套 ID。
- insertText 里的 \n 不会产生新段落，必须再 insertParagraph 才能分段。
- updateTextProperty 传 font / size 会被静默忽略：不报错，也不生效。
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CREDS_FILE = ROOT / "data" / "openapi-creds.json"
DEBUG_LOG = ROOT / "data" / "sync-debug.log"
BASE = "https://docs.qq.com"
MAX_BOLD_RANGES = 8  # 实测 8 个 range 同批会过，9 个以上容易被判参数错误


def _debug(msg: str) -> None:
    try:
        DEBUG_LOG.parent.mkdir(parents=True, exist_ok=True)
        with DEBUG_LOG.open("a", encoding="utf-8") as fp:
            fp.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} [openapi] {msg}\n")
    except Exception:
        pass


def credentials() -> dict | None:
    """读开放平台三件套；缺任何一件都当作没有。"""
    try:
        data = json.loads(CREDS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    cid = str(data.get("client_id") or "").strip()
    tok = str(data.get("access_token") or "").strip()
    oid = str(data.get("open_id") or "").strip()
    if not (cid and tok and oid):
        return None
    return {"client_id": cid, "access_token": tok, "open_id": oid,
            "saved_at": data.get("saved_at") or ""}


def save_credentials(client_id: str, access_token: str, open_id: str) -> dict:
    """存三件套。文件在 data/ 下，已被 git 忽略。"""
    if not (client_id and access_token and open_id):
        return {"ok": False, "message": "三样都得有：client_id / access_token / open_id"}
    payload = {"client_id": client_id.strip(), "access_token": access_token.strip(),
               "open_id": open_id.strip(),
               "saved_at": datetime.now().isoformat(timespec="seconds")}
    CREDS_FILE.parent.mkdir(parents=True, exist_ok=True)
    CREDS_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    try:
        CREDS_FILE.chmod(0o600)
    except OSError:
        pass
    return {"ok": True, "message": f"开放平台凭据已保存（{CREDS_FILE.stat().st_size} 字节）"}


def _request(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    creds = credentials()
    if creds is None:
        raise RuntimeError("no_openapi_cred")
    headers = {
        "Access-Token": creds["access_token"],
        "Client-Id": creds["client_id"],
        "Open-Id": creds["open_id"],
    }
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    # 本机代理会拦掉这批请求，果断绕开：这里只连腾讯文档官方域名。
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=60) as resp:
            raw = resp.read().decode("utf-8") or "{}"
            return resp.status, json.loads(raw)
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8") or "{}"
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = {"_raw": raw[:200]}
        return exc.code, parsed
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise RuntimeError(f"openapi_http_failed({exc})") from exc


def _utf16_len(text: str) -> int:
    """接口的 index 按 UTF-16 码元计，中文 1 个、emoji 2 个；不能用 len()。"""
    return len(text.encode("utf-16-le")) // 2


def openapi_file_id(cfg: dict) -> str:
    node = cfg.get("tencent_docs") or {}
    fid = str((node.get("openapi") or {}).get("file_id") or "").strip()
    if not fid:
        raise RuntimeError("no_openapi_file_id")
    return fid


def _collect(node, kind: str, out: list) -> None:
    if node.get("type") == kind:
        out.append(node)
    for child in node.get("children") or []:
        _collect(child, kind, out)


def _tail_position(doc: dict) -> int:
    """文档最后一个段落的起点，作为追加位置。"""
    paragraphs: list = []
    _collect(doc, "Paragraph", paragraphs)
    if not paragraphs:
        raise RuntimeError("openapi_doc_empty")
    return int(paragraphs[-1].get("begin") or 0)


def read_paragraphs(cfg: dict) -> list[str]:
    """读出全文段落文本，一个段落一行。纯读，不改远端任何内容。

    文本藏在 Text 节点里（Paragraph 自己的 text 是空的），所以要递归收集。
    制表符在 Text 里原样保留，对齐信息不会丢。
    """
    fid = openapi_file_id(cfg)
    code, data = _request("GET", f"/openapi/doc/v3/{fid}")
    if code != 200 or not data.get("document"):
        raise RuntimeError(f"openapi_read_failed({json.dumps(data, ensure_ascii=False)[:160]})")

    paragraphs: list = []

    def collect(node) -> None:
        if node.get("type") == "Paragraph":
            paragraphs.append(node)
        for child in node.get("children") or []:
            collect(child)

    collect(data["document"])

    out: list[str] = []
    for para in paragraphs:
        buf: list[str] = []

        def grab(node) -> None:
            if node.get("type") == "Text":
                buf.append(node.get("text") or "")
            for child in node.get("children") or []:
                grab(child)

        grab(para)
        out.append("".join(buf))
    return out


def probe(cfg: dict) -> dict:
    """只查凭证与额度，不写任何内容。"""
    if credentials() is None:
        return {"can_write": False, "reason": "no_openapi_cred",
                "hint": "没有开放平台凭据（三件套）"}
    try:
        openapi_file_id(cfg)
    except RuntimeError:
        return {"can_write": False, "reason": "no_openapi_file_id",
                "hint": "没配置开放平台的文档 ID"}
    try:
        code, data = _request("GET", "/openapi/drive/v2/util/resource-use")
    except RuntimeError as exc:
        return {"can_write": False, "reason": "openapi_unreachable", "hint": humanize(exc)}
    if data.get("ret") == 0:
        use = ((data.get("data") or {}).get("resourceUseInfos") or [{}])[0]
        return {"can_write": True, "reason": "ready",
                "quota_total": use.get("total"), "quota_used": use.get("useTotal"),
                "hint": "备用通道可用（只保文字，字体字号设不了）"}
    return {"can_write": False, "reason": "openapi_denied", "hint": humanize(json.dumps(data, ensure_ascii=False))}


def humanize(exc: Exception | str) -> str:
    raw = str(exc) if not isinstance(exc, str) else exc
    low = raw.lower()
    if "no_openapi_cred" in low:
        return "没有开放平台凭据（Client-Id / Access-Token / Open-Id 三件套）"
    if "no_openapi_file_id" in low:
        return "没配置开放平台的文档 ID"
    if "400006" in raw or "invalid_token" in low:
        return "开放平台凭据已过期，去开放平台点一次「重置」再填回来即可"
    if "openapi_http_failed" in low:
        return "连不上腾讯文档开放平台"
    if "quota" in low or "400007" in raw:
        return "开放平台调用额度用完了"
    return f"备用通道写入失败（{raw[:120]}）"


def append_entry(cfg: dict, blocks: list[dict]) -> dict:
    """把段落序列追加到文档末尾（只保内容与加粗，不设字体字号）。

    每段两步：insertText 落字，insertParagraph 分段。合并成一个请求会因坐标
    按原文档计算而越界报 400001，所以只能逐段来——这是兜底通道，慢点无妨。
    """
    fid = openapi_file_id(cfg)
    code, head = _request("GET", f"/openapi/doc/v3/{fid}")
    if code != 200 or not head.get("document"):
        raise RuntimeError(f"openapi_read_failed({json.dumps(head, ensure_ascii=False)[:160]})")

    idx = _tail_position(head["document"])
    bold_ranges: list[dict] = []
    written: list[str] = []

    for block in blocks:
        text = str(block.get("text") or "")
        start = idx
        if text:
            code, resp = _request("POST", f"/openapi/doc/v3/{fid}:batchUpdate",
                                  {"requests": [{"insertText": {"text": text,
                                                                "location": {"index": idx}}}]})
            if code != 200 or resp.get("code"):
                raise RuntimeError(f"openapi_insert_failed({json.dumps(resp, ensure_ascii=False)[:160]})")
            idx += _utf16_len(text)
            if (block.get("fmt") or {}).get("bold"):
                bold_ranges.append({"startIndex": start, "length": _utf16_len(text)})
        code, resp = _request("POST", f"/openapi/doc/v3/{fid}:batchUpdate",
                              {"requests": [{"insertParagraph": {"location": {"index": idx}}}]})
        if code != 200 or resp.get("code"):
            raise RuntimeError(f"openapi_break_failed({json.dumps(resp, ensure_ascii=False)[:160]})")
        idx += 1
        written.append(text)

    for i in range(0, len(bold_ranges), MAX_BOLD_RANGES):
        chunk = bold_ranges[i:i + MAX_BOLD_RANGES]
        code, resp = _request("POST", f"/openapi/doc/v3/{fid}:batchUpdate",
                              {"requests": [{"updateTextProperty": {
                                  "textProperty": {"bold": True}, "ranges": chunk}}]})
        if code != 200 or resp.get("code"):
            # 加粗失败不影响内容已经写进去这个事实，记一笔就好
            _debug(f"加粗失败 ranges={chunk} resp={json.dumps(resp, ensure_ascii=False)[:200]}")

    _debug(f"兜底写入完成 段数={len(written)} 加粗段={len(bold_ranges)}")
    return {"paragraphs": written, "bold_paragraphs": len(bold_ranges), "channel": "openapi"}
