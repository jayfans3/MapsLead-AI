"""QA 独立补测：scraper 边界、enrich 本地服务/合并、SSRF、真实 Edge 合成 DOM 冒烟。"""
from __future__ import annotations

import asyncio
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import pytest

from app.scraper import utils
from app.scraper.enrich import MAX_CONTACT_PAGES, enrich_company
from app.scraper.maps import (
    PLACE_JS,
    GoogleMapsScraper,
    ScraperBlocked,
    ScraperError,
    parse_proxy,
)

FIXTURES = Path(__file__).parent / "fixtures"


# ---------------------------------------------------------------------------
# pure helpers / boundary
# ---------------------------------------------------------------------------
def test_normalize_website_and_domain_edges():
    assert utils.normalize_website("HTTPS://WWW.Example.COM:443/Path?q=1#frag") == (
        "https://www.example.com/Path?q=1"
    )
    assert utils.normalize_website("http://example.com:80") == "http://example.com"
    assert utils.normalize_website("https://bücher.example/") == "https://xn--bcher-kva.example/"
    assert utils.normalize_website("http://user:pw@example.com") == ""
    assert utils.normalize_website("data:text/html,<h1>x</h1>") == ""
    assert utils.normalize_website("//cdn.example.com/a.js") == "https://cdn.example.com/a.js"
    assert utils.domain_of("https://WWW.Shop.Example.co.uk:8443/a") == "shop.example.co.uk"
    assert utils.domain_of("") == ""


def test_build_queries_combinations_dedupe_and_cap():
    # keywords x locations, kw-major order, case-insensitive dedupe
    out = utils.build_queries(
        ["coffee shop", "Coffee Shop", "dentist"],
        ["Berlin, Germany", "berlin, germany", "Sydney"],
        [],
    )
    assert out == [
        "coffee shop in Berlin, Germany",
        "coffee shop in Sydney",
        "dentist in Berlin, Germany",
        "dentist in Sydney",
    ]
    # explicit queries win (whitespace normalized, empties skipped)
    assert utils.build_queries(["kw"], ["loc"], ["  a   in  b ", "", "  ", "c"]) == ["a in b", "c"]
    # no locations -> raw keywords
    assert utils.build_queries(["  dentist  ", "", "plumber"], [], []) == ["dentist", "plumber"]
    # empty / none
    assert utils.build_queries([], [], []) == []
    assert utils.build_queries(None, None, None) == []
    # capped at 100
    kws = [f"kw{i}" for i in range(30)]
    locs = [f"loc{i}" for i in range(10)]
    capped = utils.build_queries(kws, locs, [])
    assert len(capped) == 100
    assert capped[0] == "kw0 in loc0" and capped[9] == "kw0 in loc9" and capped[10] == "kw1 in loc0"


def test_email_extraction_more_obfuscation_and_junk():
    html = """
      <p>Contact: vertrieb [at] example-shop [dot] com</p>
      <p>mailto: Info@Example-Shop.COM?subject=Hello</p>
      <p>team(at)example-shop(dot)com</p>
      <p>noreply@example-shop.com  no-reply@example-shop.com  postmaster@example-shop.com</p>
      <p>logo@2x.png  icon@3x.svg  x@sentry.io</p>
      <p>URL-encoded: team%40example-shop.com</p>
    """
    emails = utils.extract_emails_from_html(html, preferred_domain="https://www.example-shop.com/")
    assert len(emails) <= 5
    assert "info@example-shop.com" in emails
    assert "vertrieb@example-shop.com" in emails
    assert "team@example-shop.com" in emails
    assert emails[0] == "info@example-shop.com"
    for bad in ("noreply@example-shop.com", "no-reply@example-shop.com", "postmaster@example-shop.com",
                "logo@2x.png", "icon@3x.svg", "x@sentry.io"):
        assert bad not in emails


def test_socials_share_links_and_unknown_platforms_excluded():
    html = """
      <a href="https://www.facebook.com/sharer/sharer.php?u=https%3A%2F%2Fexample.com">share</a>
      <a href="https://twitter.com/intent/tweet?url=x">tweet</a>
      <a href="https://www.linkedin.com/shareArticle?mini=true&url=x">li share</a>
      <a href="https://www.instagram.com/explore/tags/coffee/">explore</a>
      <a href="https://www.youtube.com/watch?v=abc">watch</a>
      <a href="https://www.tiktok.com/@shop.example?lang=en">tt</a>
      <a href="https://www.linkedin.com/in/private-person">person</a>
      <a href="https://www.facebook.com/MyShop?ref=website">fb</a>
      <a href="https://www.instagram.com/myshop/?utm_source=ig">ig</a>
    """
    socials = utils.extract_socials_from_html(html, "https://www.myshop.de")
    assert socials["facebook"] == "https://www.facebook.com/MyShop"
    assert socials["instagram"] == "https://www.instagram.com/myshop"
    assert socials["linkedin"] == "https://www.linkedin.com/in/private-person"
    assert socials["twitter"] == ""
    assert socials["youtube"] == ""
    assert socials["tiktok"] == "https://www.tiktok.com/@shop.example"
    assert set(socials) == set(utils.SOCIAL_KEYS)


def test_ssrf_guard_blocks_private_and_non_http(monkeypatch):
    monkeypatch.delenv("ENRICH_ALLOW_PRIVATE", raising=False)
    for bad in (
        "http://127.0.0.1/", "http://127.0.0.1:8080/x", "http://localhost/",
        "http://10.0.0.1/", "http://192.168.1.10/", "http://172.16.5.4/",
        "http://169.254.169.254/latest/meta-data", "http://[::1]/", "http://0.0.0.0/",
        "file:///C:/Windows/win.ini", "gopher://127.0.0.1/", "//example.com/x", "",
    ):
        assert utils.is_public_http_url(bad) is False, bad
    assert utils.is_public_http_url("https://93.184.216.34/") is True
    # 仅在显式开启 ENRICH_ALLOW_PRIVATE 时放开（测试专用）
    monkeypatch.setenv("ENRICH_ALLOW_PRIVATE", "1")
    assert utils.is_public_http_url("http://127.0.0.1:9999/") is True
    assert utils.is_public_http_url("ftp://127.0.0.1/") is False


def test_parse_proxy_accepts_schemeless_userinfo():
    """scraper 支持无 scheme 的 user:pass@host:port（会补 http://），属于合法输入。"""
    cfg = parse_proxy("carol:TopSecretNoScheme321@127.0.0.1:8080")
    assert cfg == {
        "server": "http://127.0.0.1:8080",
        "username": "carol",
        "password": "TopSecretNoScheme321",
    }


@pytest.mark.parametrize(
    "proxy",
    [
        "carol:TopSecretNoScheme321@127.0.0.1:8080",
        "http://carol:pa#ss@127.0.0.1:8080",
        "http://carol:pa?ss@127.0.0.1:8080",
        "http://carol:pa/ss@127.0.0.1:8080",
        "http://u:IPv6Secret@[::1]:8080",
        "u:IPv6NoSchemeSecret@[::1]:8080",
    ],
)
def test_mask_proxy_never_leaks_password(proxy):
    from app.config import mask_proxy

    masked = mask_proxy(proxy)
    # BUG-01 回归：仅打码最后一个 @ 前 userinfo 的密码，不能依赖 urlsplit（# ? / 会截断）。
    for secret in (
        "TopSecretNoScheme321", "pa#ss", "pa?ss", "pa/ss", "IPv6Secret", "IPv6NoSchemeSecret",
    ):
        assert secret not in masked, masked
    assert "***" in masked, masked
    # 用户名与 host/port 必须保留（IPv6 带方括号）
    host_part = "[::1]:8080" if "[::1]" in proxy else "127.0.0.1:8080"
    assert masked.endswith("@" + host_part), masked
    assert ":***@" in masked, masked
    assert "carol" in masked or masked.startswith(("http://u:", "u:"))


def test_mask_proxy_keeps_username_only_and_bare_host():
    from app.config import mask_proxy

    # 无密码时原样返回，不破坏输入
    assert mask_proxy("http://user@127.0.0.1:8080") == "http://user@127.0.0.1:8080"
    assert mask_proxy("127.0.0.1:8080") == "127.0.0.1:8080"
    assert mask_proxy("") == ""


# ---------------------------------------------------------------------------
# enrich_company: 本地真实 HTTP 服务（仅 127.0.0.1）+ MockTransport
# ---------------------------------------------------------------------------
HOME = """<!doctype html><html><head><title>QA Home Title</title>
<meta name="description" content="QA home description"></head><body>
<a href="mailto:info@qa-shop.de">info</a>
<a href="https://www.facebook.com/qashop?ref=home">fb</a>
<a href="/contact">Contact Us</a>
<a href="/about-us">About</a>
<a href="/impressum">Impressum</a>
<a href="/kontakt">Kontakt</a>
<a href="/files/menu.pdf">Menu PDF</a>
<a href="https://external.invalid/contact">External contact</a>
</body></html>"""

CONTACT = """<html><head><title>Contact</title></head><body>
<a href="mailto:sales@qa-shop.de">sales</a>
<a href="mailto:kontakt@qa-shop.de">kontakt</a>
<a href="https://www.instagram.com/qashop">ig</a>
<a href="https://www.linkedin.com/company/qa-shop">li</a>
</body></html>"""

ABOUT = """<html><head><title>About</title></head><body>
<a href="mailto:hello@qa-shop.de">hello</a>
</body></html>"""


def test_enrich_merges_home_and_contact_pages_from_local_server(monkeypatch):
    monkeypatch.setenv("ENRICH_ALLOW_PRIVATE", "1")
    requested: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            path = self.path.split("?", 1)[0]
            requested.append(path)
            body = {"/": HOME, "/contact": CONTACT, "/about-us": ABOUT}.get(path)
            if body is None:
                self.send_response(404)
                self.end_headers()
                return
            data = body.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, fmt, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    async def _go():
        async with httpx.AsyncClient(timeout=5.0, follow_redirects=True) as client:
            return await enrich_company(client, {"website": f"http://127.0.0.1:{port}"})

    try:
        result = asyncio.run(_go())
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    assert result["fetch_status"] == "ok"
    assert result["website_title"] == "QA Home Title"
    assert result["website_description"] == "QA home description"
    # 最多抓 3 个 contact/about 页面（首页 + <=3），且全部同站
    assert 1 <= len(result["contact_pages"]) <= MAX_CONTACT_PAGES
    assert len(requested) <= 1 + MAX_CONTACT_PAGES
    assert all(p in ("/", "/contact", "/about-us", "/impressum", "/kontakt") for p in requested)
    assert not any(p.endswith(".pdf") for p in requested)
    # 合并首页 + 联系页邮箱，最多 5 个，按角色/主域排序
    emails = result["emails"]
    assert 3 <= len(emails) <= 5
    assert set(emails) >= {"info@qa-shop.de", "sales@qa-shop.de", "kontakt@qa-shop.de"}
    assert emails[0] == "info@qa-shop.de"
    assert all(e.endswith("@qa-shop.de") for e in emails)
    # 社媒规范化 + 合并
    assert result["socials"]["facebook"] == "https://www.facebook.com/qashop"
    assert result["socials"]["instagram"] == "https://www.instagram.com/qashop"
    assert result["socials"]["linkedin"] == "https://www.linkedin.com/company/qa-shop"
    assert result["socials"]["twitter"] == ""
    assert set(result["socials"]) == set(utils.SOCIAL_KEYS)


def test_enrich_mock_transport_failure_and_private_block(monkeypatch):
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        raise httpx.ConnectError("connection refused", request=request)

    monkeypatch.setenv("ENRICH_ALLOW_PRIVATE", "1")

    async def run(place):
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport, timeout=5.0) as client:
            return await enrich_company(client, place)

    res = asyncio.run(run({"website": "https://www.qa-fail.invalid/"}))
    assert res["fetch_status"] == "error"
    assert res["emails"] == [] and res["website_title"] == "" and res["contact_pages"] == []
    assert res["socials"] == {k: "" for k in utils.SOCIAL_KEYS}
    assert calls == ["https://www.qa-fail.invalid/"]

    # 未放开私有地址时绝不发起请求
    monkeypatch.delenv("ENRICH_ALLOW_PRIVATE", raising=False)
    calls.clear()
    res2 = asyncio.run(run({"website": "http://127.0.0.1:8123/"}))
    assert res2["fetch_status"] == "blocked_private"
    assert calls == []


# ---------------------------------------------------------------------------
# GoogleMapsScraper: 真实本机 Edge/Chrome + 合成 DOM（不访问外网）
# ---------------------------------------------------------------------------
SYNTHETIC_PANEL = """
<html><body>
  <h1 class="DUwDvf">QA Synthetic Cafe</h1>
  <button jsaction="pane.rating.category">Coffee shop</button>
  <button data-item-id="address" aria-label="Address: QA Street 7, 10115 Berlin, Germany"></button>
  <a data-item-id="authority" href="https://www.qa-cafe.example/?utm_source=maps">site</a>
  <button data-item-id="phone:tel:+49 30 5550 1284" aria-label="Phone: +49 30 5550 1284"></button>
  <div class="F7nice"><span aria-label="4.7 stars"></span><span class="MW4etd">4.7</span>
    <span class="UY7F9">(321)</span></div>
  <button data-item-id="oloc" aria-label="Plus code: 9F4MGCHC+XX"></button>
  <div class="PYvSYb">Synthetic description text</div>
  <a href="https://www.facebook.com/qasynthetic">fb</a>
  <a href="https://www.facebook.com/sharer/sharer.php?u=x">share</a>
</body></html>
"""


def test_real_edge_synthetic_dom_smoke():
    """不 mock 浏览器：真实启动本机 Edge/Chrome，本地合成 DOM 提取，不做任何外网导航。"""
    logs: list[tuple[str, str]] = []

    async def log(msg, level="info"):
        logs.append((level, msg))

    async def scenario():
        try:
            async with GoogleMapsScraper(log=log) as scraper:
                assert scraper.channel_used in ("msedge", "chrome", "chromium"), scraper.channel_used
                page = scraper.page
                assert page is not None
                # 证明是真实浏览器上下文：自定义 UA（非 HeadlessChrome），页面为空白页（无外网请求）
                ua = await page.evaluate("() => navigator.userAgent")
                assert "Chrome/" in ua and "HeadlessChrome" not in ua, ua
                assert (await page.evaluate("() => location.href")) == "about:blank"

                await page.set_content(SYNTHETIC_PANEL)
                raw = await page.evaluate(PLACE_JS)
                assert raw["name"] == "QA Synthetic Cafe"
                assert raw["category"] == "Coffee shop"
                assert raw["address"] == "QA Street 7, 10115 Berlin, Germany"
                assert raw["website"].startswith("https://www.qa-cafe.example/")
                assert raw["phone"] == "+49 30 5550 1284"
                assert "4.7" in raw["rating"]
                assert raw["reviews"] == "(321)"
                assert raw["plus_code"] == "9F4MGCHC+XX"
                assert raw["description"] == "Synthetic description text"
                assert any("facebook.com/qasynthetic" in u for u in raw["social_links"])
                assert any("sharer" in u for u in raw["social_links"])  # 规范化阶段再过滤

                # 正常页面不抛 ScraperBlocked
                await scraper._check_blocked()

                # 验证异常类型可捕获
                assert issubclass(ScraperBlocked, Exception)
                assert issubclass(ScraperError, Exception)

            assert scraper.page is None and scraper._browser is None
        except ScraperError as exc:
            if "无法启动浏览器" in str(exc) or "未安装 playwright" in str(exc):
                pytest.skip(f"no local browser available: {exc}")
            raise

    asyncio.run(scenario())
    assert any("浏览器已启动" in msg for _, msg in logs)
