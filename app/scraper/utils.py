"""Pure helper functions for MapsLead AI scraper (easy to unit-test offline)."""
from __future__ import annotations

import hashlib
import html as html_lib
import ipaddress
import os
import re
import socket
from urllib.parse import parse_qsl, quote_plus, unquote, urlencode, urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup

SOCIAL_KEYS = ("facebook", "instagram", "linkedin", "twitter", "youtube", "tiktok")

# ---------------------------------------------------------------------------
# Generic text helpers
# ---------------------------------------------------------------------------
_WS_RE = re.compile(r"\s+")


def clean_text(value: object) -> str:
    """Collapse whitespace and strip; None / non-str safe."""
    if value is None:
        return ""
    try:
        s = str(value)
    except Exception:
        return ""
    return _WS_RE.sub(" ", s.replace("\u00a0", " ")).strip()


# ---------------------------------------------------------------------------
# URL building / coordinates / place keys / canonical maps URL
# ---------------------------------------------------------------------------
def build_search_url(query: str, hl: str = "en", gl: str = "") -> str:
    """Build a Google Maps search URL for a query string."""
    q = quote_plus(str(query or "").strip())
    url = f"https://www.google.com/maps/search/{q}?hl={hl or 'en'}"
    if gl and str(gl).strip():
        url += f"&gl={str(gl).strip()}"
    return url


_FTID_COORD_RE = re.compile(r"!3d(-?\d+(?:\.\d+)?)!4d(-?\d+(?:\.\d+)?)")
_AT_COORD_RE = re.compile(r"@(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?)")


def _valid_coords(lat: float, lng: float) -> bool:
    return -90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0


def extract_coords_from_url(url: str) -> tuple[float | None, float | None]:
    """Extract (lat, lng) from a Google Maps URL. Prefers !3d/!4d over @lat,lng."""
    if not url:
        return None, None
    raw = str(url)
    decoded = unquote(raw)
    for text in (decoded, raw):
        m = _FTID_COORD_RE.search(text)
        if m:
            try:
                lat, lng = float(m.group(1)), float(m.group(2))
                if _valid_coords(lat, lng):
                    return lat, lng
            except ValueError:
                pass
    for text in (decoded, raw):
        m = _AT_COORD_RE.search(text)
        if m:
            try:
                lat, lng = float(m.group(1)), float(m.group(2))
                if _valid_coords(lat, lng):
                    return lat, lng
            except ValueError:
                pass
    return None, None


_FTID_RE = re.compile(r"!1s(0x[0-9a-fA-F]+(?::0x[0-9a-fA-F]+)?)")
_DATA_RE = re.compile(r"/?data=.*$", re.S)
_PLACE_PATH_RE = re.compile(r"/maps/place/([^/@?]+)", re.I)


def extract_place_key_from_url(url: str) -> str:
    """Stable key for a place: !1s ftid when present, else a deterministic hash."""
    raw = str(url or "").strip()
    decoded = unquote(raw)
    for text in (decoded, raw):
        m = _FTID_RE.search(text)
        if m:
            return m.group(1).lower()

    # Fallback: hash normalized /maps/place/ path (or URL without query/fragment/data).
    base = raw
    try:
        parts = urlsplit(decoded if decoded.startswith("http") else raw)
        path = parts.path or ""
        path = _DATA_RE.sub("", path)
        path = path.rstrip("/")
        place_m = _PLACE_PATH_RE.search(path)
        if place_m:
            source = f"/maps/place/{place_m.group(1)}"
        else:
            source = (parts.netloc + path) if parts.netloc else path
        # Keep @lat,lng part from /place/Name/@lat,lng? It differentiates same names.
        if place_m and "@" in path:
            at_part = path[path.index("@") :]
            if at_part:
                source = f"{source}{at_part}"
        if not source.strip("/"):
            source = raw
    except Exception:
        source = raw
    source = clean_text(unquote(source)).lower()
    if not source:
        source = "unknown"
    digest = hashlib.sha1(source.encode("utf-8", errors="ignore")).hexdigest()[:20]
    return f"h_{digest}"


def canonical_maps_url(url: str) -> str:
    """Strip everything from the /data= path segment onwards, keep the main place link."""
    raw = str(url or "").strip()
    if not raw:
        return ""
    idx = raw.find("/data=")
    if idx != -1:
        raw = raw[:idx]
    # drop fragment
    if "#" in raw:
        raw = raw.split("#", 1)[0]
    return raw.rstrip("?&")


# ---------------------------------------------------------------------------
# Website / domain normalization
# ---------------------------------------------------------------------------
_GOOGLE_HOST_RE = re.compile(r"(^|\.)google\.[a-z]{2,3}(\.[a-z]{2})?$", re.I)
_HOST_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-_]*[a-z0-9])?$")


def _unwrap_google_redirect(url: str) -> str:
    """Unwrap https://www.google.com/url?q=https://... redirects."""
    try:
        p = urlsplit(url)
    except Exception:
        return url
    host = (p.hostname or "").lower()
    if host and _GOOGLE_HOST_RE.search(host) and p.path.rstrip("/") == "/url":
        params = dict(parse_qsl(p.query, keep_blank_values=False))
        for key in ("q", "url"):
            target = params.get(key)
            if target and target.lower().startswith(("http://", "https://")):
                return target
    return url


def normalize_website(url: str) -> str:
    """Normalize a website URL; return '' when invalid or non-http(s)."""
    if not url:
        return ""
    s = clean_text(url)
    if not s:
        return ""
    s = html_lib.unescape(s)
    if s.startswith("//"):
        s = "https:" + s
    s = _unwrap_google_redirect(s)
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", s):
        # mailto:/tel:/javascript: etc. are rejected below if they carry a scheme.
        if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", s):
            return ""
        s = "https://" + s
    try:
        p = urlsplit(s)
    except Exception:
        return ""
    scheme = (p.scheme or "").lower()
    if scheme not in ("http", "https"):
        return ""
    if not p.netloc or p.username or p.password:
        # websites in Maps don't carry credentials; still allow none? reject creds for safety
        if p.username or p.password:
            return ""
    host = (p.hostname or "").lower().rstrip(".")
    if not host or " " in host:
        return ""
    try:
        ipaddress.ip_address(host)
        is_ip = True
    except ValueError:
        is_ip = False
    if not is_ip:
        try:
            ascii_host = host.encode("idna").decode("ascii")
        except Exception:
            return ""
        labels = ascii_host.split(".")
        if len(labels) < 2:
            return ""
        for lab in labels:
            if not lab or len(lab) > 63 or not _HOST_LABEL_RE.match(lab):
                return ""
        host = ascii_host
    try:
        port = p.port
    except ValueError:
        return ""
    netloc = host
    if ":" in host and not host.startswith("["):
        netloc = f"[{host}]"
    if port and not ((scheme == "http" and port == 80) or (scheme == "https" and port == 443)):
        netloc = f"{netloc}:{port}"
    path = p.path or ""
    query = p.query or ""
    return urlunsplit((scheme, netloc, path, query, ""))


def domain_of(url: str) -> str:
    """Return the lowercase hostname, with a leading 'www.' removed."""
    if not url:
        return ""
    s = str(url).strip()
    if not s:
        return ""
    if "://" not in s:
        s = "http://" + s
    try:
        host = (urlsplit(s).hostname or "").lower().rstrip(".")
    except Exception:
        return ""
    if host.startswith("www."):
        host = host[4:]
    return host


_MULTI_SUFFIXES = {
    "co.uk", "org.uk", "ac.uk", "gov.uk", "me.uk", "net.uk", "ltd.uk", "plc.uk",
    "com.au", "net.au", "org.au", "edu.au", "gov.au", "asn.au", "id.au",
    "co.nz", "net.nz", "org.nz", "govt.nz", "ac.nz", "school.nz",
    "com.br", "net.br", "org.br", "gov.br", "com.cn", "net.cn", "org.cn", "gov.cn",
    "co.jp", "ne.jp", "or.jp", "ac.jp", "go.jp", "ed.jp", "gr.jp",
    "com.mx", "org.mx", "gob.mx", "com.ar", "org.ar", "gob.ar", "com.tr", "org.tr", "gov.tr",
    "com.sg", "net.sg", "org.sg", "gov.sg", "com.my", "net.my", "org.my", "gov.my",
    "co.id", "or.id", "ac.id", "go.id", "co.kr", "or.kr", "ac.kr", "go.kr",
    "co.in", "net.in", "org.in", "gov.in", "ac.in", "firm.in", "gen.in", "ind.in",
    "com.hk", "org.hk", "edu.hk", "gov.hk", "com.tw", "org.tw", "edu.tw", "gov.tw",
    "co.za", "org.za", "net.za", "gov.za", "ac.za", "co.il", "org.il", "ac.il", "gov.il",
    "com.co", "org.co", "com.pe", "com.ph", "org.ph", "com.vn", "org.vn", "edu.vn",
    "co.th", "or.th", "ac.th", "go.th", "in.th", "com.ua", "org.ua", "net.ua",
    "co.at", "or.at", "gv.at", "com.pl", "net.pl", "org.pl", "edu.pl", "gov.pl",
    "com.pt", "org.pt", "co.es", "com.es", "org.es", "nom.es", "gob.es",
    "co.sa", "com.sa", "org.sa", "gov.sa", "com.eg", "com.ng", "co.ke", "co.tz",
    "com.pk", "com.bd", "com.np", "co.ve", "com.ec", "com.uy", "com.py", "com.bo",
    "com.gt", "com.do", "com.pr", "co.ma", "co.ao", "com.gh",
}


def registered_domain(host: str) -> str:
    """Approximate eTLD+1, handling common multi-level public suffixes."""
    if not host:
        return ""
    h = str(host).strip().lower()
    if "://" in h or "/" in h:
        h = domain_of(h)
    h = h.rstrip(".")
    if h.startswith("www."):
        h = h[4:]
    if not h:
        return ""
    try:
        ipaddress.ip_address(h)
        return h
    except ValueError:
        pass
    labels = [lab for lab in h.split(".") if lab]
    if len(labels) <= 2:
        return ".".join(labels)
    last2 = ".".join(labels[-2:])
    if last2 in _MULTI_SUFFIXES:
        return ".".join(labels[-3:])
    return last2


def build_queries(keywords, locations, queries) -> list[str]:
    """Build unique search queries: explicit queries win, else keywords x locations (max 100)."""

    def _as_list(value) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            raw_items = re.split(r"[\r\n]+", value)
        elif isinstance(value, (list, tuple, set)):
            raw_items = []
            for item in value:
                if item is None:
                    continue
                if isinstance(item, str) and ("\n" in item or "\r" in item):
                    raw_items.extend(re.split(r"[\r\n]+", item))
                else:
                    raw_items.append(str(item))
        else:
            raw_items = [str(value)]
        out: list[str] = []
        for item in raw_items:
            s = clean_text(item)
            if s:
                out.append(s)
        return out

    def _dedupe(items: list[str]) -> list[str]:
        seen: set[str] = set()
        result: list[str] = []
        for item in items:
            key = item.casefold()
            if key in seen:
                continue
            seen.add(key)
            result.append(item)
            if len(result) >= 100:
                break
        return result

    explicit = _as_list(queries)
    if explicit:
        return _dedupe(explicit)

    kws = _as_list(keywords)
    locs = _as_list(locations)
    if not kws:
        return []
    if not locs:
        return _dedupe(kws)
    combos: list[str] = []
    for kw in kws:
        for loc in locs:
            combos.append(f"{kw} in {loc}")
            if len(combos) >= 500:
                break
        if len(combos) >= 500:
            break
    return _dedupe(combos)


# ---------------------------------------------------------------------------
# Email extraction / filtering / ranking
# ---------------------------------------------------------------------------
_EMAIL_RE = re.compile(
    r"(?<![A-Za-z0-9._%+\-])"
    r"[A-Za-z0-9._%+\-]{1,64}@"
    r"[A-Za-z0-9](?:[A-Za-z0-9\-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9\-]{0,61}[A-Za-z0-9])?)+"
)
_MAILTO_RE = re.compile(r"mailto:([^\"'<>\s?]+)", re.I)
_CFEMAIL_RE = re.compile(r"data-cfemail\s*=\s*[\"']([0-9a-fA-F]+)[\"']", re.I)

_RESOURCE_TLDS = {
    "png", "jpg", "jpeg", "gif", "svg", "webp", "ico", "bmp", "tif", "tiff", "avif",
    "css", "js", "mjs", "map", "json", "xml", "woff", "woff2", "ttf", "otf", "eot",
    "mp4", "webm", "mp3", "wav", "ogg", "pdf", "zip", "rar", "gz", "7z",
}
_BAD_DOMAIN_TOKENS = (
    "sentry.io", "sentry", "sentry-next.wixpress.com", "wixpress.com", "wixpress",
    "example.com", "example.org", "example.net", "yourdomain", "your-domain",
    "domain.com", "email.com", "test.com", "sentry.wixpress.com",
)
_BAD_LOCALS = {
    "noreply", "no-reply", "no_reply", "donotreply", "do-not-reply", "do_not_reply",
    "mailer-daemon", "mailerdaemon", "postmaster", "abuse",
}
_HASH_LOCAL_RE = re.compile(
    r"^(?:[0-9a-f]{16,}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$",
    re.I,
)

ROLE_PREFIXES = (
    "info", "contact", "hello", "hallo", "kontakt", "sales", "office", "service",
    "support", "admin", "booking", "reception",
    "enquiries", "enquiry", "inquiries", "inquiry", "team", "mail", "email",
    "business", "marketing", "press", "careers", "jobs", "hr", "billing", "accounts",
    "finance", "orders", "customerservice", "help", "helpdesk", "hey", "hola", "salut",
    "bonjour", "ciao", "ola", "olá", "reservations", "reservation", "appointments",
)
_ROLE_RANK = {name: i for i, name in enumerate(ROLE_PREFIXES)}


def _decode_cfemail(hex_str: str) -> str:
    try:
        raw = bytes.fromhex(hex_str)
        if len(raw) < 2:
            return ""
        key = raw[0]
        return "".join(chr(b ^ key) for b in raw[1:])
    except Exception:
        return ""


def _deobfuscate(text: str) -> str:
    if not text:
        return ""
    s = html_lib.unescape(text)
    # Full-width @ / common obfuscations.
    s = s.replace("＠", "@").replace("﹫", "@")
    s = s.replace("&#64;", "@").replace("&#x40;", "@")
    # Bounded whitespace classes keep these linear on huge whitespace runs.
    ws = r"[ \t]{0,8}"
    bracket_at = ws + r"[\[\(\{（【]" + ws + r"(?:at|@)" + ws + r"[\]\)\}）】]" + ws
    bracket_dot = ws + r"[\[\(\{（【]" + ws + r"(?:dot|\.)" + ws + r"[\]\)\}）】]" + ws
    s = re.sub(bracket_at, "@", s, flags=re.I)
    s = re.sub(bracket_dot, ".", s, flags=re.I)
    # "name at domain dot com" / "name at domain.com" style (conservative).
    # Gap lengths are bounded to avoid pathological backtracking on huge whitespace runs.
    def _at_dot(m: re.Match) -> str:
        tail = re.sub(r"[ \t]{1,16}(?:\(dot\)|\[dot\]|dot)[ \t]{1,16}", ".", m.group(2), flags=re.I)
        return f"{m.group(1)}@{tail}"

    gap = r"[ \t]{1,16}"
    s = re.sub(
        r"(?<![A-Za-z0-9._%+\-])([A-Za-z0-9._%+\-]{1,64})"
        + gap
        + r"(?:\(at\)|\[at\]|at)"
        + gap
        + r"([A-Za-z0-9\-]+(?:"
        + gap
        + r"(?:\(dot\)|\[dot\]|dot)"
        + gap
        + r"[A-Za-z0-9\-]+)+)",
        _at_dot,
        s,
        flags=re.I,
    )
    return s


def _normalize_email_candidate(value: str) -> str:
    e = unquote(str(value or "")).strip().strip(".,;:()[]<>\"'").lower()
    if not e or "@" not in e:
        return ""
    local, _, domain = e.rpartition("@")
    local = local.strip(".")
    domain = domain.strip(".").lower()
    if not local or not domain or "." not in domain:
        return ""
    if len(local) > 64 or len(e) > 254:
        return ""
    if not re.match(r"^[a-z0-9._%+\-]+$", local):
        return ""
    if not re.match(r"^[a-z0-9](?:[a-z0-9\-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9\-]*[a-z0-9])?)+$", domain):
        return ""
    return f"{local}@{domain}"


def is_junk_email(email: str) -> bool:
    """Return True when an email looks like a placeholder, resource or automated address."""
    e = (email or "").strip().lower()
    if "@" not in e:
        return True
    local, _, domain = e.rpartition("@")
    if not local or not domain:
        return True
    tld = domain.rsplit(".", 1)[-1]
    if tld in _RESOURCE_TLDS:
        return True
    # e.g. icon@2x.png or logo@3x.jpg
    if re.search(r"\.(?:png|jpe?g|gif|svg|webp|css|js)$", e):
        return True
    for token in _BAD_DOMAIN_TOKENS:
        if token in domain:
            return True
    if domain in ("localhost",) or domain.endswith((".local", ".internal", ".invalid")):
        return True
    if local in _BAD_LOCALS:
        return True
    if re.match(r"^(?:no[-_.]?reply|do[-_.]?not[-_.]?reply|mailer[-_.]?daemon)(?:[-_.+].*)?$", local, re.I):
        return True
    if re.match(r"^(?:postmaster|abuse)(?:[-_.+].*)?$", local, re.I):
        return True
    if _HASH_LOCAL_RE.match(local):
        return True
    if re.match(r"^[0-9a-f]{20,}$", local, re.I):
        return True
    if len(local) > 40 and not re.search(r"[aeiou]", local):
        return True
    # typical placeholder tokens
    if local in ("email", "your", "name", "username", "user", "test", "sample", "demo") and domain in (
        "domain.com", "example.com", "email.com", "yourdomain.com", "test.com",
    ):
        return True
    if local in ("your", "yourname", "name", "email", "username") and "yourdomain" in domain:
        return True
    if re.match(r"^[a-f0-9]{32}$", local, re.I):
        return True
    return False


def rank_emails(emails, preferred_domain: str = "") -> list[str]:
    """Filter junk, de-duplicate (case-insensitive), sort by main-domain match and role prefix."""
    pref = ""
    if preferred_domain:
        pd = str(preferred_domain).strip().lower()
        if "://" in pd or "/" in pd:
            pd = domain_of(pd)
        pref = registered_domain(pd)

    unique: dict[str, str] = {}
    for raw in emails or []:
        cand = _normalize_email_candidate(raw)
        if not cand:
            continue
        if cand in unique:
            continue
        if is_junk_email(cand):
            continue
        unique[cand] = cand

    def sort_key(email: str):
        local, _, domain = email.partition("@")
        domain_rank = 0
        if pref:
            reg = registered_domain(domain)
            domain_rank = 0 if reg == pref else 1
        first = re.split(r"[._+\-0-9]", local, maxsplit=1)[0].lower()
        role_rank = _ROLE_RANK.get(local, _ROLE_RANK.get(first, 10_000))
        # generic shared inboxes before personal-looking addresses
        personal = 1 if role_rank == 10_000 else 0
        return (domain_rank, personal, role_rank, len(local), email)

    ordered = sorted(unique.values(), key=sort_key)
    return ordered[:5]


def extract_emails_from_html(html: str, preferred_domain: str = "") -> list[str]:
    """Extract, clean and rank up to 5 emails from HTML (mailto, plain text, cfemail, obfuscated)."""
    if not html:
        return []
    try:
        raw = html.decode("utf-8", errors="ignore") if isinstance(html, (bytes, bytearray)) else str(html)
    except Exception:
        raw = str(html)

    found: list[str] = []

    # 1) Cloudflare data-cfemail protection.
    for m in _CFEMAIL_RE.finditer(raw):
        decoded = _decode_cfemail(m.group(1))
        if decoded and "@" in decoded:
            found.append(decoded)

    unescaped = html_lib.unescape(raw)
    deobfuscated = _deobfuscate(unescaped)

    # 2) mailto: links.
    for m in _MAILTO_RE.finditer(unescaped + "\n" + deobfuscated):
        val = unquote(m.group(1))
        for part in re.split(r"[,;]", val):
            part = part.strip()
            if "@" in part:
                found.append(part)

    # 3) Regular expressions on text.
    for text in (unescaped, deobfuscated):
        for m in _EMAIL_RE.finditer(text):
            found.append(m.group(0))

    # 4) URL-encoded variants (e.g. %40).
    if "%40" in raw or "%2540" in raw:
        try:
            extra = unquote(unquote(raw))
            for m in _EMAIL_RE.finditer(extra):
                found.append(m.group(0))
        except Exception:
            pass

    return rank_emails(found, preferred_domain)


# ---------------------------------------------------------------------------
# Social links extraction / normalization
# ---------------------------------------------------------------------------
_SOCIAL_HOST_HINTS = (
    "facebook.com", "fb.com", "fb.me", "instagram.com", "linkedin.com",
    "tiktok.com", "youtube.com", "youtu.be", "twitter.com", "x.com",
)

_FB_EXCLUDE = {
    "sharer", "sharer.php", "share.php", "share", "dialog", "login.php", "login",
    "plugins", "plugin", "tr", "help", "policies", "policy.php", "privacy", "terms",
    "legal", "about", "ads", "business", "marketplace", "gaming", "watch", "groups",
    "events", "messages", "notifications", "bookmarks", "settings", "language",
    "photo.php", "photo", "photos", "album", "albums", "reel", "reels", "videos",
    "video", "permalink.php", "story.php", "stories", "notes", "posts", "hashtag",
    "connect", "signup", "reg", "r.php", "checkpoint", "recover", "campaign",
    "developers", "developer", "careers", "jobs", "security", "safety",
}
_FB_TABS = {"about", "reviews", "photos", "videos", "posts", "events", "services", "shop", "menu",
            "mentions", "followers", "likes", "reels", "community", "store", "offers", "notes"}
_IG_EXCLUDE = {
    "p", "reel", "reels", "tv", "explore", "stories", "accounts", "direct", "developer",
    "developers", "legal", "about", "blog", "help", "press", "api", "graphql", "challenge",
    "session", "emails", "web", "share", "sharehandle", "create", "accounts",
}
_LI_EXCLUDE_FIRST = {
    "sharearticle", "sharing", "feed", "login", "signup", "uas", "jobs", "pulse", "embed",
    "help", "legal", "about", "pricing", "premium", "sales", "marketing", "talent",
    "messaging", "notifications", "search", "mynetwork", "learning", "post", "posts",
    "company", "school", "in", "showcase", "groups", "events", "newsletters", "checkpoint",
}
_YT_TABS = {"videos", "featured", "about", "playlists", "community", "streams", "shorts", "channels", "live"}
_TT_EXCLUDE = {
    "tag", "discover", "foryou", "foryoupage", "video", "videos", "music", "live", "embed",
    "share", "login", "signup", "about", "legal", "business", "create", "upload", "explore",
    "trending", "following", "friends", "messages", "notifications", "settings", "tiktok",
}
_TW_EXCLUDE = {
    "home", "explore", "search", "hashtag", "intent", "share", "i", "login", "logout",
    "signup", "settings", "notifications", "messages", "compose", "tos", "privacy",
    "developer", "developers", "widgets", "status", "likes", "followers", "following",
    "lists", "bookmarks", "communities", "about", "download", "account", "oauth",
    "sessions", "security", "help", "en", "intent", "share", "x",
}
_TW_HANDLE_RE = re.compile(r"^[A-Za-z0-9_]{1,15}$")
_YT_CHANNEL_RE = re.compile(r"^/channel/(UC[A-Za-z0-9_\-]{20,})$")
_YT_HANDLE_RE = re.compile(r"^/@([A-Za-z0-9._\-]{2,60})$")
_YT_CUSTOM_RE = re.compile(r"^/(c|user)/([A-Za-z0-9._\-]{2,80})$")

_TRACKING_PARAMS = {
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "fbclid",
    "gclid", "igshid", "igsh", "mibextid", "ref", "ref_src", "ref_url", "share",
    "s", "t", "si", "feature", "app", "hl", "gl", "_r", "_t", "trk", "tracking",
    "locale", "lang", "yclid", "mc_cid", "mc_eid", "oly_enc_id", "oly_anon_id",
}


def _clean_social_url(url: str, base_url: str = "") -> str:
    u = (url or "").strip()
    if not u or u.startswith(("#", "mailto:", "tel:", "javascript:")):
        return ""
    u = html_lib.unescape(u)
    if u.startswith("//"):
        u = "https:" + u
    elif not re.match(r"^https?://", u, re.I):
        low = u.lower()
        first_seg = low.split("/", 1)[0]
        looks_like_host = (
            any(h in first_seg for h in _SOCIAL_HOST_HINTS)
            or first_seg.startswith("www.")
            or ("." in first_seg and " " not in first_seg)
        )
        if looks_like_host:
            u = "https://" + u.lstrip("/")
        elif base_url:
            try:
                u = urljoin(base_url, u)
            except Exception:
                return ""
        else:
            u = "https://" + u.lstrip("/")
    u = _unwrap_google_redirect(u)
    # generic google redirect wrappers: /url?q=
    try:
        p = urlsplit(u)
    except Exception:
        return ""
    host = (p.hostname or "").lower().rstrip(".")
    if not host:
        return ""
    host = host[4:] if host.startswith("www.") else host
    if host.startswith("m."):
        host = host[2:]
    if host.startswith("mobile."):
        host = host[7:]
    query_pairs = parse_qsl(p.query, keep_blank_values=False)
    # keep only non-tracking params (profile.php?id=...)
    kept = [(k, v) for k, v in query_pairs if k.lower() not in _TRACKING_PARAMS]
    path = p.path or "/"
    if not path.startswith("/"):
        path = "/" + path
    if len(path) > 1:
        path = path.rstrip("/")
    return urlunsplit((p.scheme.lower(), host, path, urlencode(kept), ""))


def _normalize_social_candidate(url: str) -> tuple[str, str, int]:
    """Return (platform, normalized_url, score); ('', '', -1) when rejected."""
    u = _clean_social_url(url)
    if not u:
        return "", "", -1
    try:
        p = urlsplit(u)
    except Exception:
        return "", "", -1
    host = p.hostname or ""
    path = p.path or "/"
    segs = [s for s in path.split("/") if s]
    first = segs[0].lower() if segs else ""
    query = dict(parse_qsl(p.query, keep_blank_values=False))

    # --- Facebook ---
    if host == "facebook.com" or host.endswith(".facebook.com") or host == "fb.com" or host.endswith(".fb.com"):
        if not segs:
            return "", "", -1
        if first in ("sharer", "sharer.php", "share.php", "share", "dialog", "plugins", "plugin",
                     "login", "login.php", "tr", "policies", "policy.php", "help", "privacy",
                     "terms", "legal", "about", "ads", "business", "marketplace", "gaming",
                     "watch", "groups", "events", "messages", "notifications", "bookmarks",
                     "settings", "connect", "signup", "checkpoint", "recover", "developers",
                     "developer", "careers", "jobs", "security", "safety", "photo.php", "photo",
                     "photos", "album", "albums", "reel", "reels", "videos", "video",
                     "permalink.php", "story.php", "stories", "notes", "posts", "hashtag",
                     "campaign", "r.php", "language"):
            return "", "", -1
        if first == "profile.php":
            pid = query.get("id")
            if not pid or not re.match(r"^\d+$", pid):
                return "", "", -1
            return "facebook", f"https://www.facebook.com/profile.php?id={pid}", 2
        if first == "pages" and len(segs) >= 2:
            # old-style /pages/Name/ID
            if len(segs) >= 3 and re.match(r"^\d+$", segs[2]):
                return "facebook", f"https://www.facebook.com/pages/{segs[1]}/{segs[2]}", 1
            return "facebook", f"https://www.facebook.com/pages/{segs[1]}", 1
        if first == "p" and len(segs) >= 2:
            return "facebook", f"https://www.facebook.com/p/{segs[1]}", 1
        # regular page: strip tabs / sub paths
        slug = segs[0]
        if len(segs) > 1 and segs[1].lower() in _FB_TABS:
            pass
        return "facebook", f"https://www.facebook.com/{slug}", 2

    # --- Instagram ---
    if host == "instagram.com" or host.endswith(".instagram.com"):
        if not segs:
            return "", "", -1
        if first in _IG_EXCLUDE or first.startswith("accounts"):
            return "", "", -1
        if not re.match(r"^[A-Za-z0-9._]{1,40}$", segs[0]):
            return "", "", -1
        return "instagram", f"https://www.instagram.com/{segs[0]}", 2

    # --- LinkedIn ---
    if host == "linkedin.com" or host.endswith(".linkedin.com"):
        if len(segs) < 2:
            return "", "", -1
        kind = segs[0].lower()
        slug = segs[1]
        if kind == "company" and re.match(r"^[A-Za-z0-9\-_%]{1,120}$", slug):
            return "linkedin", f"https://www.linkedin.com/company/{slug}", 3
        if kind == "school" and re.match(r"^[A-Za-z0-9\-_%]{1,120}$", slug):
            return "linkedin", f"https://www.linkedin.com/school/{slug}", 2
        if kind == "in" and re.match(r"^[A-Za-z0-9\-_%]{1,120}$", slug):
            return "linkedin", f"https://www.linkedin.com/in/{slug}", 1
        return "", "", -1

    # --- YouTube ---
    if host in ("youtube.com", "youtu.be") or host.endswith(".youtube.com"):
        if host == "youtu.be" or host.endswith(".youtu.be"):
            return "", "", -1  # short video links
        if not segs:
            return "", "", -1
        first_raw = segs[0]
        if first_raw.startswith("@"):
            handle = first_raw[1:]
            if re.match(r"^[A-Za-z0-9._\-]{2,60}$", handle):
                return "youtube", f"https://www.youtube.com/@{handle}", 3
            return "", "", -1
        kind = first_raw.lower()
        if kind == "channel" and len(segs) >= 2 and re.match(r"^UC[A-Za-z0-9_\-]{20,}$", segs[1]):
            return "youtube", f"https://www.youtube.com/channel/{segs[1]}", 2
        if kind in ("c", "user") and len(segs) >= 2 and re.match(r"^[A-Za-z0-9._\-]{2,80}$", segs[1]):
            return "youtube", f"https://www.youtube.com/{kind}/{segs[1]}", 2
        return "", "", -1

    # --- TikTok ---
    if host == "tiktok.com" or host.endswith(".tiktok.com"):
        if host.startswith(("vm.", "vt.", "m.")):
            return "", "", -1
        if len(segs) == 1 and segs[0].startswith("@"):
            handle = segs[0][1:]
            if re.match(r"^[A-Za-z0-9._]{2,40}$", handle):
                return "tiktok", f"https://www.tiktok.com/@{handle}", 2
        return "", "", -1

    # --- Twitter / X ---
    if host in ("twitter.com", "x.com") or host.endswith(".twitter.com") or host.endswith(".x.com"):
        if len(segs) != 1:
            return "", "", -1
        handle = segs[0].lstrip("@")
        if first in _TW_EXCLUDE or not _TW_HANDLE_RE.match(handle):
            return "", "", -1
        return "twitter", f"https://x.com/{handle}", 2

    return "", "", -1


def extract_socials_from_urls(urls, base_url: str = "") -> dict[str, str]:
    """Pick the best profile URL per platform from a list of candidate URLs."""
    best: dict[str, tuple[int, int, str]] = {}
    for idx, raw in enumerate(urls or []):
        if not raw:
            continue
        url = str(raw)
        if not any(h in url.lower() for h in _SOCIAL_HOST_HINTS):
            continue
        platform, norm, score = _normalize_social_candidate(url)
        if not platform or not norm:
            continue
        prev = best.get(platform)
        if prev is None or score > prev[0]:
            best[platform] = (score, idx, norm)
    result = {key: "" for key in SOCIAL_KEYS}
    for platform, (_, _, norm) in best.items():
        result[platform] = norm
    return result


def normalize_social_url(url: str) -> tuple[str, str]:
    """Normalize a single social URL; returns (platform, url) or ('', '')."""
    platform, norm, _ = _normalize_social_candidate(url)
    return platform, norm


def _socials_from_soup(soup, raw: str, base_url: str = "") -> dict[str, str]:
    """Extract socials using an already-built soup (plus regex fallback on raw HTML)."""
    urls: list[str] = []
    # Prefer real <a href> links.
    if soup is not None:
        try:
            for a in soup.find_all("a", href=True):
                href = a.get("href")
                if href:
                    urls.append(str(href).strip())
        except Exception:
            pass
    # Also catch URLs inside scripts / data attributes / plain text.
    for m in re.finditer(r"https?://[^\s\"'<>()]+", html_lib.unescape(raw)):
        urls.append(m.group(0))
    resolved: list[str] = []
    for u in urls:
        if any(h in u.lower() for h in _SOCIAL_HOST_HINTS):
            try:
                resolved.append(urljoin(base_url, u) if base_url and not re.match(r"^https?://", u, re.I) else u)
            except Exception:
                resolved.append(u)
    return extract_socials_from_urls(resolved, base_url)


def extract_socials_from_html(html: str, base_url: str = "") -> dict[str, str]:
    """Extract the six social profile URLs from HTML, excluding share/login/video/hashtag links."""
    if not html:
        return {key: "" for key in SOCIAL_KEYS}
    try:
        raw = html.decode("utf-8", errors="ignore") if isinstance(html, (bytes, bytearray)) else str(html)
    except Exception:
        raw = str(html)
    return _socials_from_soup(_make_soup(raw), raw, base_url)


# ---------------------------------------------------------------------------
# HTML parsing and contact page discovery
# ---------------------------------------------------------------------------
class _LinkStr(str):
    """A str subclass carrying optional anchor text (.text)."""

    text: str

    def __new__(cls, url: str, text: str = ""):
        obj = super().__new__(cls, url)
        obj.text = text or ""
        return obj


def _make_soup(html: str):
    try:
        return BeautifulSoup(html, "lxml")
    except Exception:
        try:
            return BeautifulSoup(html, "html.parser")
        except Exception:
            return None


def parse_html(html: str, base_url: str = "") -> dict:
    """Parse title/description/emails/socials/links from an HTML document (single soup)."""
    result = {
        "title": "",
        "description": "",
        "emails": [],
        "socials": {key: "" for key in SOCIAL_KEYS},
        "links": [],
    }
    if not html:
        return result
    try:
        raw = html.decode("utf-8", errors="ignore") if isinstance(html, (bytes, bytearray)) else str(html)
    except Exception:
        raw = str(html)
    soup = _make_soup(raw)
    result["title"] = _title_from_soup(soup, raw)
    result["description"] = _description_from_soup(soup)
    result["emails"] = extract_emails_from_html(raw)
    result["socials"] = _socials_from_soup(soup, raw, base_url)

    links: list[str] = []
    seen: set[str] = set()
    if soup is not None:
        for a in soup.find_all("a", href=True):
            href = str(a.get("href") or "").strip()
            if not href or href.startswith(("#", "mailto:", "tel:", "javascript:", "data:")):
                continue
            full = urljoin(base_url, href) if base_url else href
            try:
                p = urlsplit(full)
            except Exception:
                continue
            if p.scheme.lower() not in ("http", "https") or not p.netloc:
                continue
            clean_url = urlunsplit((p.scheme.lower(), p.netloc, p.path or "/", p.query, ""))
            if clean_url in seen:
                continue
            seen.add(clean_url)
            text = clean_text(a.get_text(" ", strip=True))
            links.append(_LinkStr(clean_url, text))
    result["links"] = links
    return result


def _title_from_soup(soup, raw: str) -> str:
    if soup is not None:
        if soup.title and soup.title.string:
            t = clean_text(soup.title.string)
            if t:
                return t[:300]
        for sel in (
            'meta[property="og:title"]',
            'meta[name="twitter:title"]',
            'meta[name="title"]',
        ):
            tag = soup.select_one(sel)
            if tag and tag.get("content"):
                t = clean_text(tag.get("content"))
                if t:
                    return t[:300]
        h1 = soup.find("h1")
        if h1:
            t = clean_text(h1.get_text(" ", strip=True))
            if t:
                return t[:300]
    m = re.search(r"<title[^>]*>(.*?)</title>", raw, re.I | re.S)
    if m:
        return clean_text(html_lib.unescape(m.group(1)))[:300]
    return ""


def _description_from_soup(soup) -> str:
    if soup is not None:
        for sel in (
            'meta[name="description"]',
            'meta[property="og:description"]',
            'meta[name="twitter:description"]',
        ):
            tag = soup.select_one(sel)
            if tag and tag.get("content"):
                d = clean_text(tag.get("content"))
                if d:
                    return d[:600]
    return ""


def _extract_title(raw: str) -> str:
    return _title_from_soup(_make_soup(raw), raw)


def _extract_description(raw: str) -> str:
    return _description_from_soup(_make_soup(raw))


_CONTACT_WORDS = (
    "contact", "contacts", "contactez", "contacto", "contato", "contatti", "contactar",
    "kontakt", "kontak", "kontakty", "yhteystiedot", "iletisim", "iletişim", "kapcsolat",
    "联系", "联系我们", "聯絡", "お問い合わせ", "お問合せ", "контакты", "контакт",
    "contact-us", "contactus", "contact_us", "get-in-touch", "getintouch", "reach-us",
)
_ABOUT_WORDS = (
    "about", "about-us", "aboutus", "about_us", "impressum", "imprint", "legal-notice",
    "ueber-uns", "über-uns", "über uns", "nosotros", "sobre-nosotros", "quienes-somos",
    "chi-siamo", "quem-somos", "关于我们", "關於我們", "公司简介", "会社概要", "会社情報",
    "over-ons", "om-oss", "o-nas", "who-we-are", "whoweare", "our-story", "ourstory",
    "company", "company-info", "profile",
)
_RESOURCE_EXT_RE = re.compile(
    r"\.(?:pdf|jpe?g|png|gif|svg|webp|ico|bmp|tiff?|avif|zip|rar|7z|gz|tar|"
    r"docx?|xlsx?|pptx?|csv|txt|rtf|odt|ods|mp4|webm|mov|avi|mp3|wav|ogg|"
    r"css|js|mjs|json|xml|rss|atom|woff2?|ttf|otf|eot)$",
    re.I,
)


_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff]")


def _alias_set(words) -> set[str]:
    out: set[str] = set()
    for w in words:
        w = w.lower()
        if _CJK_RE.search(w):
            continue
        norm = re.sub(r"[\W_]+", "", w, flags=re.UNICODE)
        if norm:
            out.add(norm)
    return out


_CONTACT_ALIASES = _alias_set(_CONTACT_WORDS)
_ABOUT_ALIASES = _alias_set(_ABOUT_WORDS)
_CJK_CONTACT = tuple(w for w in _CONTACT_WORDS if _CJK_RE.search(w))
_CJK_ABOUT = tuple(w for w in _ABOUT_WORDS if _CJK_RE.search(w))


def _keyword_kind(path_query: str, anchor: str) -> int:
    """0 = contact-like (highest priority), 1 = about/impressum, -1 = none."""
    raw_text = f"{unquote(path_query or '')} {anchor or ''}".lower()
    if not raw_text.strip():
        return -1
    for w in _CJK_CONTACT:
        if w in raw_text:
            return 0
    for w in _CJK_ABOUT:
        if w in raw_text:
            return 1
    parts = re.findall(r"[^\W_]+", raw_text, flags=re.UNICODE)
    tokens = set(parts)
    compact = "".join(parts)
    if (tokens & _CONTACT_ALIASES) or compact in _CONTACT_ALIASES:
        return 0
    if (tokens & _ABOUT_ALIASES) or compact in _ABOUT_ALIASES:
        return 1
    return -1


def find_contact_links(links, base_url: str, limit: int = 3) -> list[str]:
    """Pick up to `limit` same-site contact/about pages, contact-like pages first."""
    if not links or limit <= 0:
        return []
    base_dom = registered_domain(domain_of(base_url)) if base_url else ""
    base_no_frag = (base_url or "").split("#", 1)[0].split("?", 1)[0].rstrip("/")

    candidates: list[tuple[int, int, int, str]] = []
    seen: set[str] = set()
    order = 0
    for item in links:
        if isinstance(item, dict):
            url = str(item.get("url") or item.get("href") or "")
            text = str(item.get("text") or item.get("label") or "")
        elif isinstance(item, (tuple, list)) and len(item) >= 2:
            url, text = str(item[0]), str(item[1] or "")
        else:
            url = str(item or "")
            text = str(getattr(item, "text", "") or "")
        url = url.strip()
        if not url or url.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        full = urljoin(base_url, url) if base_url else url
        try:
            p = urlsplit(full)
        except Exception:
            continue
        if p.scheme.lower() not in ("http", "https") or not p.netloc:
            continue
        host = (p.hostname or "").lower().rstrip(".")
        if not host:
            continue
        if base_dom:
            if registered_domain(host) != base_dom:
                continue
        host_part = f"[{host}]" if ":" in host else host
        try:
            port = p.port
        except ValueError:
            continue
        netloc = f"{host_part}:{port}" if port else host_part
        clean_url = urlunsplit((p.scheme.lower(), netloc, p.path or "/", p.query, ""))
        if _RESOURCE_EXT_RE.search(p.path or ""):
            continue
        # Skip anchors-only links / homepage.
        if not (p.path or "").strip("/") and not p.query:
            continue
        if clean_url.rstrip("/") == base_no_frag:
            continue
        if clean_url in seen:
            continue
        kind = _keyword_kind(f"{p.path}?{p.query}" if p.query else p.path, text)
        if kind < 0:
            continue
        depth = len([s for s in (p.path or "").split("/") if s])
        seen.add(clean_url)
        candidates.append((kind, depth, order, clean_url))
        order += 1
    candidates.sort(key=lambda c: (c[0], c[1], c[2]))
    return [c[3] for c in candidates[:limit]]


# ---------------------------------------------------------------------------
# SSRF guard
# ---------------------------------------------------------------------------
def _env_allow_private() -> bool:
    return str(os.getenv("ENRICH_ALLOW_PRIVATE", "")).strip().lower() in ("1", "true", "yes", "on")


def is_public_http_url(url: str) -> bool:
    """True only for http(s) URLs whose DNS answers are all public routable addresses."""
    if not url or not isinstance(url, str):
        return False
    u = url.strip()
    if not u or any(ch.isspace() for ch in u):
        return False
    try:
        p = urlsplit(u)
    except Exception:
        return False
    if p.scheme.lower() not in ("http", "https"):
        return False
    try:
        host = (p.hostname or "").strip().lower().rstrip(".")
        port = p.port or (443 if p.scheme.lower() == "https" else 80)
    except ValueError:
        return False
    if not host:
        return False
    if _env_allow_private():
        return True
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except Exception:
        return False
    if not infos:
        return False
    for info in infos:
        try:
            addr_str = info[4][0]
            ip = ipaddress.ip_address(addr_str.split("%", 1)[0])
            if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
                ip = ip.ipv4_mapped
            if (
                ip.is_private
                or ip.is_loopback
                or ip.is_link_local
                or ip.is_multicast
                or ip.is_reserved
                or ip.is_unspecified
                or not ip.is_global
            ):
                return False
        except Exception:
            return False
    return True
