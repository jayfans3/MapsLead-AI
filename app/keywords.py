"""行业关键词发现：Google 搜索建议 + 专业工具直达链接。

核心能力独立于 FastAPI 与前端：
- ``fetch_google_suggest`` 调用 Google Suggest 公共接口（无需 API Key）；
- ``industry_keywords`` 汇总建议词与 Google Ads 关键词规划师 / Trends /
  Search Console 链接，网络不可达时退回本地扩展词并明确标注来源；
- HTTP 路由仅做参数校验与转发。
"""
from __future__ import annotations

import json
import os
from typing import Awaitable, Callable
from urllib.parse import quote_plus

import httpx
from fastapi import APIRouter, HTTPException, Query

GOOGLE_SUGGEST_URL = "https://suggestqueries.google.com/complete/search"
TIMEOUT = 4.0
MAX_KEYWORDS = 12
MAX_QUERY = 80


def _has_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def resolve_locale(query: str, hl: str | None = None, gl: str | None = None) -> tuple[str, str]:
    """按输入语言选择默认地区/语言；调用方显式传入时以传入为准。"""
    cjk = _has_cjk(query)
    return (hl or ("zh-CN" if cjk else "en")), (gl or ("cn" if cjk else "us"))


def tool_links(query: str, hl: str = "zh-CN") -> list[dict]:
    """Google 专业关键词/搜索工具直达链接（均为官方公开页面）。"""
    q = quote_plus(query)
    lang = quote_plus(hl)
    return [
        {
            "key": "google_search",
            "label": "Google 搜索该行业",
            "url": f"https://www.google.com/search?q={q}&hl={lang}",
            "note": "看自然搜索结果与相关搜索词",
        },
        {
            "key": "keyword_planner",
            "label": "Google Ads 关键词规划师",
            "url": f"https://ads.google.com/aw/keywordplanner/ideas/new?keyword={q}&hl={lang}",
            "note": "需登录 Google Ads 账号，可看搜索量、竞争度与更多词",
        },
        {
            "key": "google_trends",
            "label": "Google Trends",
            "url": f"https://trends.google.com/trends/explore?q={q}&hl={lang}",
            "note": "看行业词的搜索热度与地区分布",
        },
        {
            "key": "search_console",
            "label": "Google Search Console",
            "url": "https://search.google.com/search-console",
            "note": "查你自己网站已获得的 Google 搜索词（需验证站点）",
        },
    ]


def local_suggestions(query: str) -> list[str]:
    """Google 不可达时的本地扩展词，仅作参考。"""
    q = " ".join(query.split())
    if not q:
        return []
    if _has_cjk(q):
        suffixes = ["", "公司", "服务", "机构", "哪家好", "推荐", "价格", "解决方案"]
    else:
        suffixes = ["", " companies", " services", " near me", " providers",
                    " pricing", " solutions", " software"]
    out: list[str] = []
    seen: set[str] = set()
    for suffix in suffixes:
        word = f"{q}{suffix}".strip()
        key = word.lower()
        if word and key not in seen:
            seen.add(key)
            out.append(word)
    return out[:MAX_KEYWORDS]


def parse_suggest(text: str) -> list[str]:
    """解析 Google Suggest ``client=firefox`` 返回的 ``[query, [suggestions]]``。"""
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return []
    if not isinstance(data, list) or len(data) < 2 or not isinstance(data[1], list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in data[1]:
        if not isinstance(item, str):
            continue
        word = " ".join(item.split())
        key = word.lower()
        if word and len(word) <= MAX_QUERY and key not in seen:
            seen.add(key)
            out.append(word)
        if len(out) >= MAX_KEYWORDS:
            break
    return out


def _decode_body(raw: bytes) -> str:
    for encoding in ("utf-8", "latin-1"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return ""


async def fetch_google_suggest(
    query: str,
    *,
    hl: str = "zh-CN",
    gl: str = "cn",
    timeout: float = TIMEOUT,
    client: httpx.AsyncClient | None = None,
) -> list[str]:
    """请求 Google 搜索建议；网络异常向上抛出，由调用方决定兜底。"""
    params = {"client": "firefox", "q": query, "hl": hl, "gl": gl}
    proxy = (os.getenv("KEYWORD_PROXY") or "").strip() or None

    async def _call(http: httpx.AsyncClient) -> list[str]:
        response = await http.get(GOOGLE_SUGGEST_URL, params=params)
        response.raise_for_status()
        return parse_suggest(_decode_body(response.content))

    if client is not None:
        return await _call(client)
    options: dict = {"timeout": timeout, "follow_redirects": True, "trust_env": True,
                     "headers": {"Accept-Language": f"{hl},en;q=0.8"}}
    if proxy:
        options["proxy"] = proxy
    async with httpx.AsyncClient(**options) as http:
        return await _call(http)


SuggestFetcher = Callable[[str, str, str], Awaitable[list[str]]]


async def industry_keywords(
    query: str,
    *,
    hl: str | None = None,
    gl: str | None = None,
    fetcher: SuggestFetcher | None = None,
) -> dict:
    """返回行业关键词建议与专业工具链接。

    ``fetcher(query, hl, gl)`` 可注入（测试或自定义数据源）；默认走 Google Suggest。
    网络失败或返回为空时回退本地扩展词，``source`` 字段如实标注 ``google`` 或 ``local``。
    """
    cleaned = " ".join(str(query or "").split())
    if not cleaned or len(cleaned) > MAX_QUERY:
        raise ValueError(f"请输入 1–{MAX_QUERY} 字的行业名称。")
    lang, geo = resolve_locale(cleaned, hl, gl)
    keywords: list[str] = []
    source = "local"
    note = ""
    try:
        if fetcher is not None:
            keywords = await fetcher(cleaned, lang, geo)
        else:
            keywords = await fetch_google_suggest(cleaned, hl=lang, gl=geo)
    except Exception as error:  # noqa: BLE001 - 网络失败必须可降级
        note = f"Google 搜索建议暂不可达（{type(error).__name__}），以下为本地扩展词参考。"
    if keywords:
        source = "google"
        note = "来自 Google 搜索建议（suggestqueries.google.com），点击词条可填入行业名称。"
    else:
        keywords = local_suggestions(cleaned)
        if not note:
            note = "Google 未返回相关建议，以下为本地扩展词参考。"
    return {
        "query": cleaned,
        "hl": lang,
        "gl": geo,
        "source": source,
        "keywords": keywords,
        "links": tool_links(cleaned, lang),
        "note": note,
    }


router = APIRouter(prefix="/api/auto-send", tags=["Keywords"])


@router.get("/keywords", summary="行业相关关键词（Google 搜索建议）")
async def api_industry_keywords(
    q: str = Query(..., min_length=1, max_length=MAX_QUERY),
    hl: str | None = Query(None, max_length=16),
    gl: str | None = Query(None, max_length=8),
) -> dict:
    try:
        return await industry_keywords(q, hl=hl, gl=gl)
    except ValueError as error:
        raise HTTPException(400, str(error)) from None
