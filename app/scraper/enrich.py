"""Async website enrichment: fetch homepage (and contact/about pages) to extract emails and socials."""
from __future__ import annotations

import asyncio
import re
from urllib.parse import urljoin

import httpx

from .utils import (
    SOCIAL_KEYS,
    clean_text,
    domain_of,
    find_contact_links,
    is_public_http_url,
    normalize_website,
    parse_html,
    rank_emails,
    registered_domain,
)

MAX_BYTES = 1_500_000
MAX_REDIRECTS = 5
MAX_CONTACT_PAGES = 3
REQUEST_TIMEOUT = httpx.Timeout(15.0, connect=7.0)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
REQUEST_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

_REDIRECT_CODES = (301, 302, 303, 307, 308)
_CHARSET_RE = re.compile(r"charset\s*=\s*[\"']?([A-Za-z0-9._\-]+)", re.I)
_META_CHARSET_RE = re.compile(rb"<meta[^>]+charset\s*=\s*[\"']?([A-Za-z0-9._\-]+)", re.I)


def _empty_result(status: str = "no_website") -> dict:
    return {
        "emails": [],
        "socials": {key: "" for key in SOCIAL_KEYS},
        "website_title": "",
        "website_description": "",
        "fetch_status": status,
        "contact_pages": [],
    }


def _is_textual_content_type(content_type: str) -> bool:
    ct = (content_type or "").split(";", 1)[0].strip().lower()
    if not ct:
        return True  # be lenient when the server omits Content-Type
    if ct.startswith("text/"):
        return True
    if ct in ("application/xhtml+xml", "application/xhtml"):
        return True
    if "html" in ct:
        return True
    return False


def _decode_body(data: bytes, content_type: str = "") -> str:
    if not data:
        return ""
    if data.startswith(b"\xef\xbb\xbf"):
        return data.decode("utf-8-sig", errors="replace")
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return data.decode("utf-16", errors="replace")
        except Exception:
            pass
    encodings: list[str] = []
    m = _CHARSET_RE.search(content_type or "")
    if m:
        encodings.append(m.group(1))
    m2 = _META_CHARSET_RE.search(data[:4096])
    if m2:
        try:
            encodings.append(m2.group(1).decode("ascii", errors="ignore"))
        except Exception:
            pass
    encodings.append("utf-8")
    for enc in encodings:
        enc_norm = (enc or "").strip().lower()
        if not enc_norm or enc_norm in ("iso-8859-1", "latin1", "latin-1"):
            # try utf-8 before falling back to latin-1
            try:
                return data.decode("utf-8")
            except UnicodeDecodeError:
                return data.decode("latin-1", errors="replace")
        try:
            return data.decode(enc_norm)
        except (LookupError, UnicodeDecodeError):
            continue
    return data.decode("utf-8", errors="replace")


async def _check_public(url: str, cache: dict[str, bool] | None = None) -> bool:
    """Run the (blocking) DNS/SSRF check off the event loop, caching per enrich call."""
    if cache is not None:
        cached = cache.get(url)
        if cached is not None:
            return cached
    ok = await asyncio.to_thread(is_public_http_url, url)
    if cache is not None:
        cache[url] = ok
    return ok


async def _parse_html_async(html: str, base_url: str) -> dict:
    """Parse HTML off the event loop (BeautifulSoup/lxml are blocking)."""
    return await asyncio.to_thread(parse_html, html, base_url)


async def _fetch_page(
    client: httpx.AsyncClient,
    url: str,
    checked: dict[str, bool] | None = None,
) -> dict:
    """Stream a URL with manual redirect handling, SSRF re-check and a 1.5MB cap."""
    current = url
    try:
        for _ in range(MAX_REDIRECTS + 1):
            if not await _check_public(current, checked):
                return {"status": "blocked_private", "html": "", "final_url": current, "truncated": False}
            async with client.stream(
                "GET",
                current,
                follow_redirects=False,
                timeout=REQUEST_TIMEOUT,
                headers=REQUEST_HEADERS,
            ) as resp:
                code = int(resp.status_code)
                if code in _REDIRECT_CODES:
                    location = resp.headers.get("location")
                    if not location:
                        return {"status": f"http_{code}", "html": "", "final_url": str(resp.url), "truncated": False}
                    nxt = urljoin(str(resp.url) or current, location)
                    if not nxt.lower().startswith(("http://", "https://")):
                        return {"status": f"http_{code}", "html": "", "final_url": str(resp.url), "truncated": False}
                    current = nxt
                    continue
                if not (200 <= code < 300):
                    return {"status": f"http_{code}", "html": "", "final_url": str(resp.url), "truncated": False}
                content_type = resp.headers.get("content-type") or ""
                if not _is_textual_content_type(content_type):
                    return {"status": "not_html", "html": "", "final_url": str(resp.url), "truncated": False}
                buf = bytearray()
                truncated = False
                async for chunk in resp.aiter_bytes():
                    if not chunk:
                        continue
                    remaining = MAX_BYTES - len(buf)
                    if remaining <= 0:
                        truncated = True
                        break
                    if len(chunk) > remaining:
                        buf.extend(chunk[:remaining])
                        truncated = True
                        break
                    buf.extend(chunk)
                html = _decode_body(bytes(buf), content_type)
                return {
                    "status": "ok",
                    "html": html,
                    "final_url": str(resp.url) or current,
                    "truncated": truncated,
                }
        return {"status": "error", "html": "", "final_url": current, "truncated": False}
    except (httpx.TimeoutException, TimeoutError):
        return {"status": "timeout", "html": "", "final_url": current, "truncated": False}
    except asyncio.CancelledError:
        raise
    except Exception:
        return {"status": "error", "html": "", "final_url": current, "truncated": False}


async def enrich_company(client: httpx.AsyncClient, place: dict) -> dict:
    """Enrich one place with emails/socials/meta from its website. Never raises (except cancel)."""
    result = _empty_result("error")
    try:
        place = place or {}
        website_raw = place.get("website") or ""
        website = normalize_website(website_raw)
        if not website:
            result["fetch_status"] = "no_website"
            return result
        checked: dict[str, bool] = {}
        if not await _check_public(website, checked):
            result["fetch_status"] = "blocked_private"
            return result

        home = await _fetch_page(client, website, checked)
        home_status = str(home.get("status") or "error")
        if home_status != "ok":
            result["fetch_status"] = home_status
            return result

        final_url = home.get("final_url") or website
        parsed = await _parse_html_async(home.get("html") or "", final_url)
        site_domain = registered_domain(domain_of(final_url or website))

        emails: list[str] = rank_emails(parsed.get("emails") or [], site_domain)
        socials = {key: "" for key in SOCIAL_KEYS}
        for key in SOCIAL_KEYS:
            val = (parsed.get("socials") or {}).get(key) or ""
            socials[key] = val
        title = clean_text(parsed.get("title"))[:300]
        description = clean_text(parsed.get("description"))[:600]

        contact_pages: list[str] = []
        social_count = sum(1 for v in socials.values() if v)
        if len(emails) < 2 or social_count < 2:
            try:
                candidates = find_contact_links(parsed.get("links") or [], final_url, limit=MAX_CONTACT_PAGES)
            except Exception:
                candidates = []
            # Avoid the homepage itself and duplicates
            clean_candidates: list[str] = []
            seen = {website.rstrip("/"), final_url.rstrip("/")}
            for cand in candidates:
                if cand.rstrip("/") in seen:
                    continue
                seen.add(cand.rstrip("/"))
                clean_candidates.append(cand)
            clean_candidates = clean_candidates[:MAX_CONTACT_PAGES]
            if clean_candidates:
                fetched = await asyncio.gather(
                    *[_fetch_page(client, u, checked) for u in clean_candidates],
                    return_exceptions=True,
                )
                for url, page in zip(clean_candidates, fetched):
                    if isinstance(page, Exception) or not isinstance(page, dict):
                        continue
                    if page.get("status") != "ok":
                        continue
                    page_final = page.get("final_url") or url
                    page_parsed = await _parse_html_async(page.get("html") or "", page_final)
                    contact_pages.append(url)
                    for em in page_parsed.get("emails") or []:
                        emails.append(em)
                    page_socials = page_parsed.get("socials") or {}
                    for key in SOCIAL_KEYS:
                        if not socials.get(key) and page_socials.get(key):
                            socials[key] = page_socials[key]
                    if not title:
                        title = clean_text(page_parsed.get("title"))[:300]
                    if not description:
                        description = clean_text(page_parsed.get("description"))[:600]

        emails = rank_emails(emails, site_domain)[:5]
        result.update(
            {
                "emails": emails,
                "socials": socials,
                "website_title": title,
                "website_description": description,
                "fetch_status": "ok",
                "contact_pages": contact_pages,
            }
        )
        return result
    except asyncio.CancelledError:
        raise
    except Exception:
        result["fetch_status"] = "error"
        return result
