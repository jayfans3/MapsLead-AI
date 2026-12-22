"""Playwright-based Google Maps scraper (search briefs + place details)."""
from __future__ import annotations

import asyncio
import html as html_lib
import inspect
import os
import random
import re
import time
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

from .utils import (
    SOCIAL_KEYS,
    build_search_url,
    canonical_maps_url,
    clean_text,
    extract_coords_from_url,
    extract_place_key_from_url,
    extract_socials_from_urls,
    normalize_website,
)

try:  # playwright is a hard dependency at runtime, keep import errors readable
    from playwright.async_api import Error as PlaywrightError
    from playwright.async_api import TimeoutError as PlaywrightTimeoutError
except Exception:  # pragma: no cover - allows importing pure helpers without playwright
    class PlaywrightError(Exception):
        pass

    class PlaywrightTimeoutError(PlaywrightError):
        pass


class ScraperBlocked(Exception):
    """Raised when Google blocks the scraper (consent failure, captcha, unusual traffic)."""


class ScraperError(Exception):
    """Raised for setup/navigation/extraction failures."""


DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# Reject-like buttons are tried first, then accept-like ones.
REJECT_BUTTON_TEXTS = [
    "Reject all", "Alle ablehnen", "Rechazar todo", "Tout refuser", "Rifiuta tutto",
    "Weiger alles", "Odrzuć wszystko", "Odmítnout vše", "全部拒绝", "すべて拒否", "모두 거부",
]
ACCEPT_BUTTON_TEXTS = [
    "Accept all", "I agree", "Agree", "Alle akzeptieren", "Aceptar todo", "Tout accepter",
    "Accetta tutto", "Alles accepteren", "Zaakceptuj wszystko", "Přijmout vše",
    "全部接受", "同意", "すべて同意", "모두 수락",
]

_CONSENT_JS = r"""
(args) => {
  const rejectTexts = (args && args.reject) || [];
  const acceptTexts = (args && args.accept) || [];
  const scope = (args && args.scope) || "any";
  const norm = (s) => (s || "").replace(/\s+/g, " ").trim().toLowerCase();
  let roots = [document];
  if (scope === "dialog") {
    const dialogs = Array.from(document.querySelectorAll('[role="dialog"], [aria-modal="true"], form[action*="consent"]'));
    if (!dialogs.length) return "";
    roots = dialogs;
  }
  const nodes = [];
  roots.forEach((root) => {
    try {
      root.querySelectorAll('button, [role="button"], a[role="button"], input[type="submit"], input[type="button"]').forEach((el) => nodes.push(el));
    } catch (e) {}
  });
  const visible = (el) => {
    try {
      if (el.disabled) return false;
      const style = window.getComputedStyle(el);
      if (style && (style.display === "none" || style.visibility === "hidden")) return false;
      const rect = el.getBoundingClientRect();
      return rect.width > 0 && rect.height > 0;
    } catch (e) { return true; }
  };
  const labelOf = (el) => norm(el.getAttribute('aria-label') || el.value || el.innerText || el.textContent || "");
  const matches = (label, text) => {
    const t = norm(text);
    return !!t && (label === t || label.indexOf(t) !== -1);
  };
  for (const el of nodes) {
    if (!visible(el)) continue;
    const label = labelOf(el);
    if (!label) continue;
    for (const t of rejectTexts) {
      if (matches(label, t)) { el.click(); return "reject:" + t; }
    }
  }
  for (const el of nodes) {
    if (!visible(el)) continue;
    const label = labelOf(el);
    if (!label) continue;
    for (const t of acceptTexts) {
      if (matches(label, t)) { el.click(); return "accept:" + t; }
    }
  }
  return "";
}
"""

_BLOCKED_JS = r"""
() => {
  const text = document.body ? (document.body.innerText || "").slice(0, 6000).toLowerCase() : "";
  const title = (document.title || "").toLowerCase();
  const captcha = !!document.querySelector(
    'form#captcha-form, #captcha-form, iframe[src*="/sorry/"], iframe[src*="captcha"], iframe[title*="challenge"]'
  );
  const unusual = /unusual traffic|automated queries|systems have detected|detected unusual/.test(text)
    || /unusual traffic|sorry/.test(title);
  return {url: location.href || "", captcha: captcha, unusual: unusual};
}
"""

_SEARCH_STATE_JS = r"""
() => {
  const feed = document.querySelector('div[role="feed"]');
  const h1 = document.querySelector('h1.DUwDvf')
    || document.querySelector('div[role="main"] h1')
    || document.querySelector('h1');
  const text = document.body ? (document.body.innerText || "").slice(0, 5000) : "";
  const lower = text.toLowerCase();
  const empty = /google maps can't find|google maps 找不到|google maps 无法找到|no results found|could not find/i.test(lower);
  return {
    feed: !!feed,
    feedLinks: feed ? feed.querySelectorAll('a.hfpxzc').length : 0,
    hasH1: !!h1,
    h1: h1 ? String(h1.innerText || h1.textContent || "").replace(/\s+/g, " ").trim() : "",
    placeUrl: /\/maps\/place\//i.test(location.pathname || ""),
    empty: empty,
    href: location.href || ""
  };
}
"""

_BRIEFS_JS = r"""
() => {
  const anchors = Array.from(document.querySelectorAll('div[role="feed"] a.hfpxzc'));
  return anchors.map((a) => {
    let name = a.getAttribute('aria-label') || a.getAttribute('title') || '';
    if (!name) {
      const h = a.querySelector('.qBF1Pd, .fontHeadlineSmall, h3');
      name = h ? (h.innerText || h.textContent || '') : (a.innerText || '');
    }
    return {
      href: a.href || a.getAttribute('href') || '',
      name: String(name || '').replace(/\s+/g, ' ').trim()
    };
  }).filter((x) => x.href);
}
"""

_SCROLL_FEED_JS = r"""
() => {
  const feed = document.querySelector('div[role="feed"]');
  if (!feed) return {feed: false, end: false, height: 0, top: 0, before: 0, count: 0};
  const before = feed.scrollTop || 0;
  try { feed.scrollTop = feed.scrollHeight; } catch (e) {}
  try { if (feed.scrollTo) feed.scrollTo(0, feed.scrollHeight); } catch (e) {}
  try { window.scrollTo(0, document.body ? document.body.scrollHeight : 0); } catch (e) {}
  return {
    feed: true,
    end: false,
    height: feed.scrollHeight || 0,
    top: feed.scrollTop || 0,
    before: before,
    count: feed.querySelectorAll('a.hfpxzc').length
  };
}
"""

_FEED_END_JS = r"""
() => {
  const text = document.body ? (document.body.innerText || "") : "";
  return !!document.querySelector('.HlvSq')
    || /you've reached the end of the list|已到达列表末尾|已到达列表的末尾/i.test(text);
}
"""

PLACE_JS = r"""
() => {
  const out = {
    name: "", category: "", address: "", website: "", phone: "",
    rating: "", reviews: "", price: "", plus_code: "", description: "",
    hours: {}, hours_summary: "", social_links: []
  };
  const clean = (s) => (s == null ? "" : String(s).replace(/\u00a0/g, " ").replace(/\s+/g, " ").trim());
  const textOf = (sel) => {
    try {
      const el = document.querySelector(sel);
      return el ? clean(el.innerText || el.textContent || "") : "";
    } catch (e) { return ""; }
  };
  const stripPrefix = (s) => {
    if (!s) return "";
    const str = clean(s);
    const cleaned = str.replace(/^[^:：]{1,28}[:：]\s*/, "");
    return cleaned !== str ? clean(cleaned) : str;
  };

  try {
    out.name = textOf('h1.DUwDvf') || textOf('div[role="main"] h1') || textOf('h1');
  } catch (e) {}

  try {
    out.category = textOf('button[jsaction*="category"]')
      || textOf('div.DkEaL')
      || textOf('button.DkEaL')
      || textOf('button[jsaction*="pane.rating.category"]');
  } catch (e) {}

  try {
    const addrEl = document.querySelector('button[data-item-id="address"]');
    if (addrEl) {
      const label = clean(addrEl.getAttribute('aria-label') || "");
      out.address = stripPrefix(label) || clean(addrEl.innerText || addrEl.textContent || "");
    }
    if (!out.address) out.address = textOf('[data-item-id="address"]');
  } catch (e) {}

  try {
    const webEl = document.querySelector('a[data-item-id="authority"]');
    if (webEl) {
      out.website = clean(webEl.href || webEl.getAttribute('href') || webEl.getAttribute('aria-label') || "");
    }
  } catch (e) {}

  try {
    const telEl = document.querySelector('button[data-item-id^="phone:tel:"]')
      || document.querySelector('a[href^="tel:"]');
    if (telEl) {
      const id = telEl.getAttribute('data-item-id') || "";
      if (id.indexOf('phone:tel:') === 0) {
        let val = id.slice('phone:tel:'.length);
        try { val = decodeURIComponent(val); } catch (e) {}
        out.phone = clean(val);
      }
      if (!out.phone) {
        out.phone = stripPrefix(telEl.getAttribute('aria-label') || "")
          || clean(telEl.innerText || telEl.textContent || "");
      }
      if (!out.phone && telEl.getAttribute('href')) {
        out.phone = clean((telEl.getAttribute('href') || '').replace(/^tel:/i, ''));
      }
    }
  } catch (e) {}

  try {
    const starEl = document.querySelector('div.F7nice span[aria-label*="star"]');
    if (starEl) {
      out.rating = clean(starEl.getAttribute('aria-label') || starEl.innerText || starEl.textContent || "");
    }
    if (!out.rating) out.rating = textOf('span.MW4etd') || textOf('div.F7nice span.MW4etd');
  } catch (e) {}

  try {
    let rev = textOf('span.UY7F9');
    if (!rev) {
      const revEl = document.querySelector('div.F7nice span[aria-label*="review"], span[aria-label*="review"]');
      if (revEl) {
        const label = clean(revEl.getAttribute('aria-label') || "");
        const m = label.match(/([\d.,\s\u00a0\u202f]+)\s*(?:reviews?|Bewertung|评价)/i);
        rev = m ? m[1] : "";
      }
    }
    out.reviews = clean(rev);
  } catch (e) {}

  try {
    const priceEl = document.querySelector('span[aria-label*="Price"], span[aria-label*="price"], span.mgr77e');
    if (priceEl) {
      out.price = stripPrefix(priceEl.getAttribute('aria-label') || "")
        || clean(priceEl.innerText || priceEl.textContent || "");
    }
  } catch (e) {}

  try {
    const pcEl = document.querySelector('button[data-item-id="oloc"]');
    if (pcEl) {
      out.plus_code = stripPrefix(pcEl.getAttribute('aria-label') || "")
        || clean(pcEl.innerText || pcEl.textContent || "");
    }
  } catch (e) {}

  try {
    const hours = {};
    const rows = document.querySelectorAll('div[jsaction*="openhours"] table tr, table.eK4R0e tr');
    rows.forEach((tr) => {
      try {
        const tds = tr.querySelectorAll('td');
        let day = "";
        let val = "";
        if (tds.length >= 2) {
          day = clean(tds[0].innerText || tds[0].textContent || "");
          val = clean(tds[1].innerText || tds[1].textContent || "");
        }
        if ((!day || !val) && tr.getAttribute('aria-label')) {
          const label = clean(tr.getAttribute('aria-label'));
          const m = label.match(/^(.+?)\s*[,:]\s*(.+)$/);
          if (m && !day) { day = clean(m[1]); val = clean(m[2]); }
        }
        if (day && val) hours[day] = val;
      } catch (e) {}
    });
    out.hours = hours;
    if (!Object.keys(hours).length) {
      const hourEls = document.querySelectorAll(
        'div[jsaction*="openhours"], div[aria-label*="Hours"], div[aria-label*="hours"], div[aria-label*="Öffnungszeiten"]'
      );
      for (const el of hourEls) {
        const label = clean(el.getAttribute('aria-label') || "");
        if (label) { out.hours_summary = label; break; }
      }
    }
  } catch (e) {}

  try {
    const sels = ['div.PYvSYb', 'div.WeS02d', 'div[data-item-id*="description"]', 'div[jsaction*="description"]'];
    for (const s of sels) {
      const t = textOf(s);
      if (t) { out.description = t; break; }
    }
    if (!out.description) {
      const meta = document.querySelector('meta[name="description"], meta[property="og:description"]');
      if (meta) out.description = clean(meta.getAttribute('content') || "");
    }
  } catch (e) {}

  try {
    const re = /(?:facebook\.com|fb\.com|instagram\.com|linkedin\.com|tiktok\.com|youtube\.com|youtu\.be|twitter\.com|x\.com)/i;
    const seen = {};
    document.querySelectorAll('a[href]').forEach((a) => {
      const href = a.href || a.getAttribute('href') || "";
      if (href && re.test(href) && !seen[href]) {
        seen[href] = 1;
        if (out.social_links.length < 60) out.social_links.push(href);
      }
    });
  } catch (e) {}

  return out;
}
"""


# ---------------------------------------------------------------------------
# Pure helpers (testable offline)
# ---------------------------------------------------------------------------
def browser_channel_candidates(env_value: str | None = None) -> list[str | None]:
    """[SCRAPER_BROWSER_CHANNEL, None (chromium), 'msedge', 'chrome'] deduped."""
    raw = os.getenv("SCRAPER_BROWSER_CHANNEL") if env_value is None else env_value
    raw = raw.strip() if isinstance(raw, str) else raw
    candidates: list[str | None] = [raw if raw else None, None, "msedge", "chrome"]
    out: list[str | None] = []
    for c in candidates:
        if c not in out:
            out.append(c)
    return out


def parse_proxy(proxy) -> dict | None:
    """Parse a proxy string into a Playwright proxy config dict."""
    if not proxy:
        return None
    if isinstance(proxy, dict):
        cfg = dict(proxy)
        return cfg or None
    raw = str(proxy).strip()
    if not raw:
        return None
    if "://" not in raw:
        raw = "http://" + raw
    try:
        p = urlsplit(raw)
    except Exception as exc:
        raise ScraperError("代理地址格式无效") from exc
    scheme = (p.scheme or "http").lower()
    if scheme in ("socks5h", "socks"):
        scheme = "socks5"
    if scheme not in ("http", "https", "socks5"):
        raise ScraperError(f"不支持的代理协议: {scheme}（支持 http/https/socks5）")
    host = p.hostname
    if not host:
        raise ScraperError("代理地址缺少主机名")
    try:
        port = p.port
    except ValueError as exc:
        raise ScraperError("代理端口无效") from exc
    if not port:
        raise ScraperError("代理地址缺少端口")
    username = unquote(p.username) if p.username is not None else None
    password = unquote(p.password) if p.password is not None else None
    if scheme == "socks5" and (username or password):
        raise ScraperError("SOCKS 代理不支持用户名/密码认证，请改用 HTTP 代理或免认证 SOCKS5 代理")
    host_part = f"[{host}]" if ":" in host and not host.startswith("[") else host
    server = f"{scheme}://{host_part}:{port}"
    cfg: dict[str, str] = {"server": server}
    if username is not None:
        cfg["username"] = username
    if password is not None:
        cfg["password"] = password
    return cfg


def _sanitize_error(exc: object, limit: int = 300) -> str:
    text = str(exc or "")
    text = re.sub(r"://[^/@\s]+@", "://***@", text)
    text = re.sub(r"(password|passwd|pwd)\s*[=:]\s*\S+", r"\1=***", text, flags=re.I)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit]


def add_query_params(url: str, params: dict) -> str:
    try:
        p = urlsplit(url)
    except Exception:
        return url
    q = dict(parse_qsl(p.query, keep_blank_values=True))
    for k, v in params.items():
        if v is None:
            continue
        v_str = str(v)
        if v_str != "":
            q[str(k)] = v_str
    return urlunsplit((p.scheme, p.netloc, p.path, urlencode(q), p.fragment))


def _name_from_url(url: str) -> str:
    if not url:
        return ""
    try:
        path = urlsplit(url).path or ""
    except Exception:
        path = str(url)
    m = re.search(r"/maps/place/([^/@?]+)", path, re.I)
    if m:
        name = unquote(m.group(1)).replace("+", " ")
        return clean_text(name)
    return ""


def _briefs_from_links(items) -> list[dict]:
    briefs: list[dict] = []
    seen: set[str] = set()
    if not isinstance(items, list):
        return briefs
    for item in items:
        if not isinstance(item, dict):
            continue
        href = str(item.get("href") or item.get("url") or "").strip()
        if not href or not href.lower().startswith(("http://", "https://")):
            continue
        # Only keep actual place links (not /maps/search/... or random links).
        if "/maps/place/" not in href and "!1s0x" not in href.lower():
            continue
        key = extract_place_key_from_url(href)
        if not key or key in seen:
            continue
        seen.add(key)
        name = clean_text(item.get("name") or "") or _name_from_url(href)
        briefs.append({"href": href, "name": name, "place_key": key})
    return briefs


def _strip_label(value: object) -> str:
    s = clean_text(html_lib.unescape(str(value or "")))
    if not s:
        return ""
    m = re.match(r"^([^\d:：]{1,26})\s*[:：]\s*(.+)$", s)
    if m:
        return m.group(2).strip()
    return s


def _clean_address(value: object) -> str:
    s = _strip_label(value)
    return s[:400]


def _clean_phone(value: object) -> str:
    s = html_lib.unescape(str(value or ""))
    try:
        s = unquote(s)
    except Exception:
        pass
    s = clean_text(s)
    s = re.sub(r"^(?:phone|tel|telephone|telefon|téléphone|teléfono|telefono|电话|電話)\s*[:：]\s*", "", s, flags=re.I)
    s = clean_text(s)
    if sum(1 for ch in s if ch.isdigit()) < 5:
        return ""
    return s[:60]


def _parse_rating(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        rating = float(value)
    else:
        s = str(value).strip().replace(",", ".")
        m = re.search(r"\d+(?:\.\d+)?", s)
        if not m:
            return None
        try:
            rating = float(m.group(0))
        except ValueError:
            return None
    if 0.0 < rating <= 5.0:
        return round(rating, 2)
    if rating == 0.0:
        return 0.0
    return None


def _parse_reviews(value: object) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value) if value >= 0 else None
    s = str(value).strip()
    if not s:
        return None
    m = re.search(r"(\d[\d.,\s\u00a0\u202f]*)\s*(?:reviews?|Bewertungen?|评价)", s, re.I)
    if m:
        s = m.group(1)
    elif re.search(r"stars?", s, re.I):
        return None
    digits = re.sub(r"\D", "", s)
    if not digits:
        return None
    try:
        return int(digits)
    except ValueError:
        return None


_DAY_ALIASES = {
    "mon": "Monday", "monday": "Monday",
    "tue": "Tuesday", "tues": "Tuesday", "tuesday": "Tuesday",
    "wed": "Wednesday", "weds": "Wednesday", "wednesday": "Wednesday",
    "thu": "Thursday", "thur": "Thursday", "thurs": "Thursday", "thursday": "Thursday",
    "fri": "Friday", "friday": "Friday",
    "sat": "Saturday", "saturday": "Saturday",
    "sun": "Sunday", "sunday": "Sunday",
}


def _clean_hours(raw_hours) -> dict[str, str]:
    result: dict[str, str] = {}
    if not isinstance(raw_hours, dict):
        return result
    for day, val in raw_hours.items():
        d = clean_text(day)
        v = clean_text(val)
        if d and v:
            result[d] = v
    return result


def _parse_hours_summary(summary: object) -> dict[str, str]:
    s = clean_text(html_lib.unescape(str(summary or "")))
    if not s:
        return {}
    s = re.sub(r"^(?:hours|opening hours|open hours|öffnungszeiten)\s*[:：]\s*", "", s, flags=re.I)
    result: dict[str, str] = {}
    parts = re.split(r"[;\n]+|\s*\|\s*", s)
    for part in parts:
        m = re.match(
            r"^\s*(Mon(?:day)?|Tue(?:sday|s)?|Wed(?:nesday)?|Thu(?:rsday|rs|r)?|Fri(?:day)?|Sat(?:urday)?|Sun(?:day)?)"
            r"\s*[:,]?\s*(.+)$",
            part,
            re.I,
        )
        if not m:
            continue
        day = _DAY_ALIASES.get(m.group(1).lower())
        val = clean_text(m.group(2))
        if day and val:
            result[day] = val
    if result:
        return result
    return {"Hours": s[:300]}


def _empty_place(brief: dict, query: str) -> dict:
    href = str(brief.get("href") or brief.get("maps_url") or "").strip()
    lat, lng = extract_coords_from_url(href)
    place_key = str(brief.get("place_key") or "").strip() or extract_place_key_from_url(href or str(query or ""))
    name = clean_text(brief.get("name") or "") or _name_from_url(href)
    return {
        "place_key": place_key,
        "name": name,
        "category": "",
        "industry": "",
        "description": "",
        "positioning": "",
        "ai_opportunities": [],
        "phone": "",
        "website": "",
        "emails": [],
        "facebook": "",
        "instagram": "",
        "linkedin": "",
        "twitter": "",
        "youtube": "",
        "tiktok": "",
        "address": "",
        "rating": None,
        "reviews": None,
        "price": "",
        "hours": {},
        "latitude": lat,
        "longitude": lng,
        "plus_code": "",
        "maps_url": canonical_maps_url(href) or href,
        "source_query": query,
        "is_demo": 0,
        "analyzed_by": "",
        "extra": {},
    }


def _place_from_raw(brief: dict, raw: dict, final_url: str, query: str) -> dict:
    """Combine PLACE_JS raw output and final URL into the unified results contract."""
    brief = brief or {}
    raw = raw if isinstance(raw, dict) else {}
    href = str(brief.get("href") or brief.get("maps_url") or "").strip()
    final_url = str(final_url or "").strip()

    place = _empty_place(brief, query)
    place["extra"] = {}

    # place_key: prefer ftid from final URL, keep brief key if final is only a hash
    final_key = extract_place_key_from_url(final_url) if final_url else ""
    if final_key and not final_key.startswith("h_"):
        place["place_key"] = final_key
    elif brief.get("place_key"):
        place["place_key"] = str(brief.get("place_key"))
    elif final_key:
        place["place_key"] = final_key

    name = clean_text(raw.get("name")) or clean_text(brief.get("name")) or _name_from_url(final_url or href)
    if name:
        place["name"] = name
    place["category"] = clean_text(raw.get("category"))[:160]
    place["address"] = _clean_address(raw.get("address"))
    place["website"] = normalize_website(raw.get("website") or "")
    place["phone"] = _clean_phone(raw.get("phone"))
    place["rating"] = _parse_rating(raw.get("rating"))
    place["reviews"] = _parse_reviews(raw.get("reviews"))
    place["price"] = _strip_label(raw.get("price"))[:40]
    place["plus_code"] = _strip_label(raw.get("plus_code"))[:80]

    hours = _clean_hours(raw.get("hours"))
    if not hours and raw.get("hours_summary"):
        hours = _parse_hours_summary(raw.get("hours_summary"))
    place["hours"] = hours

    description = clean_text(raw.get("description"))
    if description:
        place["description"] = description[:1200]

    socials = extract_socials_from_urls(raw.get("social_links") or [], base_url=final_url or href)
    for key in SOCIAL_KEYS:
        place[key] = socials.get(key, "")

    lat, lng = extract_coords_from_url(final_url)
    if lat is None or lng is None:
        lat2, lng2 = extract_coords_from_url(href)
        if lat is None:
            lat = lat2
        if lng is None:
            lng = lng2
    place["latitude"] = lat
    place["longitude"] = lng

    if final_url and "/maps/" in final_url:
        place["maps_url"] = canonical_maps_url(final_url) or final_url
    elif href:
        place["maps_url"] = canonical_maps_url(href) or href
    return place


# ---------------------------------------------------------------------------
# Scraper
# ---------------------------------------------------------------------------
class GoogleMapsScraper:
    """Async context manager wrapping a headless browser for Google Maps scraping."""

    def __init__(self, log=None, check_cancel=None, headless=True, proxy=None, hl="en", gl=""):
        self.log = log
        self.check_cancel = check_cancel
        self.headless = bool(headless)
        self.proxy = proxy
        self.hl = (str(hl).strip() if hl else "en") or "en"
        self.gl = str(gl).strip() if gl else ""
        self.user_agent = DEFAULT_USER_AGENT
        self._proxy_cfg = parse_proxy(proxy) if proxy else None
        self._pw = None
        self._browser = None
        self._context = None
        self.page = None
        self._started = False
        self.channel_used: str | None = None

    # -- logging / cancellation ------------------------------------------------
    async def _log(self, message: str, level: str = "info") -> None:
        if self.log is None:
            return
        try:
            try:
                res = self.log(message, level)
            except TypeError:
                res = self.log(message)
            if inspect.isawaitable(res):
                await res
        except Exception:
            pass

    async def _check_cancel(self) -> None:
        if self.check_cancel is None:
            return
        res = self.check_cancel()
        if inspect.isawaitable(res):
            await res

    async def _sleep_random(self, lo: float, hi: float) -> None:
        await asyncio.sleep(random.uniform(lo, hi))

    # -- lifecycle -------------------------------------------------------------
    async def __aenter__(self) -> "GoogleMapsScraper":
        try:
            await self._start()
        except BaseException:
            await self.close()
            raise
        return self

    async def __aexit__(self, exc_type, exc, tb) -> bool:
        await self.close()
        return False

    async def _route_handler(self, route) -> None:
        try:
            if route.request.resource_type in ("image", "media", "font"):
                await route.abort()
            else:
                await route.continue_()
        except Exception:
            try:
                await route.continue_()
            except Exception:
                pass

    async def _start(self) -> None:
        if self._started and self.page is not None:
            return
        try:
            from playwright.async_api import async_playwright
        except Exception as exc:
            raise ScraperError("未安装 playwright，请先运行: pip install playwright") from exc
        try:
            self._pw = await async_playwright().start()
        except Exception as exc:
            raise ScraperError(f"启动 Playwright 失败: {_sanitize_error(exc)}") from exc

        launch_args = [
            "--disable-blink-features=AutomationControlled",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-dev-shm-usage",
        ]
        errors: list[str] = []
        for channel in browser_channel_candidates():
            kwargs: dict = {"headless": self.headless, "args": list(launch_args)}
            if channel:
                kwargs["channel"] = channel
            if self._proxy_cfg:
                kwargs["proxy"] = dict(self._proxy_cfg)
            label = channel or "chromium"
            try:
                self._browser = await self._pw.chromium.launch(**kwargs)
                self.channel_used = label
                await self._log(f"浏览器已启动 (channel={label}, headless={self.headless})", "info")
                break
            except Exception as exc:
                errors.append(f"{label}: {_sanitize_error(exc, 200)}")
                await self._log(f"浏览器 channel={label} 启动失败，尝试下一个", "debug")
                self._browser = None
                continue
        if self._browser is None:
            await self._safe_stop_pw()
            detail = "; ".join(errors[-2:]) if errors else "unknown"
            raise ScraperError(
                "无法启动浏览器。请安装 Chrome 或 Edge，或运行 `playwright install chromium` 安装内置 Chromium。"
                f" 详情: {detail}"
            )

        try:
            self._context = await self._browser.new_context(
                user_agent=self.user_agent,
                viewport={"width": 1366, "height": 900},
                locale="en-US",
                extra_http_headers={"Accept-Language": "en-US,en;q=0.9"},
            )
            try:
                await self._context.add_init_script(
                    "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
                    "Object.defineProperty(navigator, 'languages', {get: () => ['en-US', 'en']});"
                )
            except Exception:
                pass
            self.page = await self._context.new_page()
            try:
                self.page.set_default_timeout(15000)
                self.page.set_default_navigation_timeout(30000)
            except Exception:
                pass
            await self.page.route("**/*", self._route_handler)
            self._started = True
        except Exception as exc:
            await self.close()
            raise ScraperError(f"初始化浏览器上下文失败: {_sanitize_error(exc)}") from exc

    async def _safe_stop_pw(self) -> None:
        pw = self._pw
        self._pw = None
        if pw is not None:
            try:
                await pw.stop()
            except Exception:
                pass

    async def close(self) -> None:
        self._started = False
        for obj, meth in ((self.page, "close"), (self._context, "close"), (self._browser, "close")):
            if obj is None:
                continue
            try:
                await getattr(obj, meth)()
            except Exception:
                pass
        self.page = None
        self._context = None
        self._browser = None
        self.channel_used = None
        await self._safe_stop_pw()

    def _require_page(self):
        if not self._started or self.page is None:
            raise ScraperError("浏览器尚未启动，请使用 `async with GoogleMapsScraper(...)` 上下文")
        return self.page

    # -- consent / blocking ----------------------------------------------------
    async def _click_consent(self, scope: str = "any") -> str:
        try:
            res = await self.page.evaluate(
                _CONSENT_JS,
                {"reject": REJECT_BUTTON_TEXTS, "accept": ACCEPT_BUTTON_TEXTS, "scope": scope},
            )
            return str(res or "")
        except Exception:
            return ""

    async def _handle_consent(self) -> None:
        page = self.page
        if page is None:
            return
        for attempt in range(2):
            try:
                url = (page.url or "").lower()
            except Exception:
                url = ""
            if "consent.google" in url or "consent.youtube" in url or "/consent" in url:
                clicked = await self._click_consent("any") or await self._click_consent("dialog")
                if not clicked:
                    raise ScraperBlocked("无法自动处理 Google 同意（consent）页面")
                await self._log("已处理 Google consent 页面", "debug")
                deadline = time.monotonic() + 10.0
                while time.monotonic() < deadline:
                    await asyncio.sleep(0.25)
                    try:
                        cur = (page.url or "").lower()
                    except Exception:
                        cur = ""
                    if "consent.google" not in cur and "consent.youtube" not in cur and "/consent" not in cur:
                        try:
                            await page.wait_for_load_state("domcontentloaded", timeout=5000)
                        except Exception:
                            pass
                        return
                if attempt == 1:
                    raise ScraperError("Google 同意页面处理后未跳转")
                continue
            else:
                clicked = await self._click_consent("dialog")
                if clicked:
                    await self._log("已处理 Google consent 弹窗", "debug")
                    await asyncio.sleep(0.35)
                return

    async def _check_blocked(self) -> None:
        page = self.page
        if page is None:
            return
        try:
            url = (page.url or "").lower()
        except Exception:
            url = ""
        if "/sorry/" in url:
            raise ScraperBlocked("Google 检测到异常流量（/sorry/），请稍后重试或更换代理")
        try:
            info = await page.evaluate(_BLOCKED_JS)
        except Exception:
            info = {}
        if not isinstance(info, dict):
            return
        if info.get("captcha"):
            raise ScraperBlocked("Google 要求完成验证码（captcha），暂时无法继续抓取")
        if info.get("unusual") or "/sorry/" in str(info.get("url") or "").lower():
            raise ScraperBlocked("Google 检测到异常流量（unusual traffic），请稍后重试或更换代理")

    # -- search ----------------------------------------------------------------
    async def _collect_briefs(self, page) -> list[dict]:
        try:
            raw = await page.evaluate(_BRIEFS_JS)
        except Exception:
            return []
        return _briefs_from_links(raw)

    async def _feed_end(self, page) -> bool:
        try:
            return bool(await page.evaluate(_FEED_END_JS))
        except Exception:
            return False

    async def search_briefs(self, query: str, max_results: int = 20) -> list[dict]:
        page = self._require_page()
        try:
            limit = int(max_results)
        except Exception:
            limit = 20
        if limit <= 0:
            return []
        await self._check_cancel()

        url = build_search_url(query, hl=self.hl, gl=self.gl)
        try:
            try:
                await page.goto(url, wait_until="domcontentloaded", timeout=30000)
            except PlaywrightTimeoutError:
                pass  # inspect whatever loaded in time
        except Exception as exc:
            raise ScraperError(f"打开 Google Maps 搜索页失败: {_sanitize_error(exc)}") from exc

        await self._handle_consent()
        await self._check_blocked()

        # Wait for feed / single place / empty result.
        state: dict = {}
        deadline = time.monotonic() + 15.0
        checks = 0
        while True:
            await self._check_cancel()
            try:
                cur_url = (page.url or "").lower()
            except Exception:
                cur_url = ""
            if "consent.google" in cur_url or "/consent" in cur_url:
                await self._handle_consent()
            try:
                evaluated = await page.evaluate(_SEARCH_STATE_JS)
                state = evaluated if isinstance(evaluated, dict) else {}
            except Exception:
                state = {}
            if state.get("feed") or state.get("placeUrl"):
                break
            if state.get("empty"):
                return []
            if state.get("hasH1"):
                break
            checks += 1
            if checks % 4 == 0:
                await self._check_blocked()
            if time.monotonic() >= deadline:
                await self._log("搜索页等待超时，返回空结果", "warning")
                return []
            await asyncio.sleep(0.25)

        await self._check_blocked()

        if not state.get("feed"):
            # Single place result (redirected to /maps/place/... or a lone result panel).
            href = str(state.get("href") or "").strip()
            try:
                href = href or (page.url or "")
            except Exception:
                pass
            if not href:
                return []
            name = clean_text(state.get("h1") or "")
            if not name:
                try:
                    title = await page.title()
                    name = re.sub(r"\s*-\s*Google Maps\s*$", "", clean_text(title))
                except Exception:
                    name = ""
            if not name:
                name = _name_from_url(href)
            key = extract_place_key_from_url(href)
            return [{"href": href, "name": name, "place_key": key}][:limit]

        # Feed mode: collect initially, then scroll until limit / end / stall.
        briefs = await self._collect_briefs(page)
        if len(briefs) >= limit:
            return briefs[:limit]
        seen = {b["place_key"] for b in briefs}
        stall = 0
        rounds = 0
        max_rounds = 40
        scroll_deadline = time.monotonic() + 75.0

        while len(briefs) < limit and rounds < max_rounds and time.monotonic() < scroll_deadline:
            await self._check_cancel()
            rounds += 1
            before_len = len(briefs)
            try:
                info = await page.evaluate(_SCROLL_FEED_JS)
            except PlaywrightTimeoutError:
                break
            except Exception:
                break
            if not isinstance(info, dict) or not info.get("feed"):
                break
            await self._sleep_random(0.6, 1.2)
            if rounds % 2 == 0:
                try:
                    await page.mouse.move(420, 520)
                    await page.mouse.wheel(0, 1400)
                except Exception:
                    pass
                await self._sleep_random(0.25, 0.5)

            for b in await self._collect_briefs(page):
                if b["place_key"] not in seen:
                    seen.add(b["place_key"])
                    briefs.append(b)
            if len(briefs) >= limit:
                break
            if await self._feed_end(page):
                for b in await self._collect_briefs(page):
                    if b["place_key"] not in seen and len(briefs) < limit:
                        seen.add(b["place_key"])
                        briefs.append(b)
                break
            if len(briefs) <= before_len:
                stall += 1
                if stall >= 3:
                    try:
                        await page.mouse.move(420, 520)
                        await page.mouse.wheel(0, 1600)
                        await self._sleep_random(0.4, 0.8)
                        for b in await self._collect_briefs(page):
                            if b["place_key"] not in seen and len(briefs) < limit:
                                seen.add(b["place_key"])
                                briefs.append(b)
                    except Exception:
                        pass
                    break
            else:
                stall = 0
            if rounds % 3 == 0:
                await self._check_blocked()

        await self._log(f"搜索完成: query={query!r}, 收集 {len(briefs[:limit])} 条", "info")
        return briefs[:limit]

    # -- place detail ----------------------------------------------------------
    async def fetch_place(self, brief: dict, query: str) -> dict:
        page = self._require_page()
        brief = brief or {}
        href = str(brief.get("href") or brief.get("maps_url") or "").strip()
        if not href:
            raise ScraperError("地点详情链接为空")
        await self._check_cancel()

        params = {"hl": self.hl}
        if self.gl:
            params["gl"] = self.gl
        url = add_query_params(href, params)
        try:
            try:
                await page.goto(url, wait_until="domcontentloaded", timeout=30000)
            except PlaywrightTimeoutError:
                await self._log("地点详情页加载超时，尝试继续提取", "warning")
        except Exception as exc:
            raise ScraperError(f"打开地点详情失败: {_sanitize_error(exc)}") from exc

        await self._handle_consent()
        await self._check_blocked()

        try:
            await page.wait_for_selector("h1", timeout=12000)
        except PlaywrightTimeoutError as exc:
            await self._check_blocked()
            try:
                cur_url = (page.url or "").lower()
            except Exception:
                cur_url = ""
            if "consent.google" in cur_url or "/consent" in cur_url:
                await self._handle_consent()
                try:
                    await page.wait_for_selector("h1", timeout=8000)
                except Exception as exc2:
                    raise ScraperError("地点详情页未找到标题（h1）") from exc2
            else:
                raise ScraperError("地点详情页未找到标题（h1）") from exc
        except Exception as exc:
            if isinstance(exc, ScraperError):
                raise
            raise ScraperError(f"地点详情页加载失败: {_sanitize_error(exc)}") from exc

        await self._sleep_random(0.5, 1.0)
        await self._check_cancel()
        await self._check_blocked()

        try:
            raw = await page.evaluate(PLACE_JS)
        except Exception as exc:
            raise ScraperError(f"解析地点详情失败: {_sanitize_error(exc)}") from exc

        try:
            final_url = page.url or href
        except Exception:
            final_url = href
        return _place_from_raw(brief, raw if isinstance(raw, dict) else {}, final_url, query)

    def fallback_place(self, brief: dict, query: str) -> dict:
        """Return a minimal place dict preserving list-card info when detail extraction fails."""
        return _empty_place(brief or {}, query)
