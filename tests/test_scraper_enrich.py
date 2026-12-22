"""Offline tests for app.scraper.enrich using httpx.MockTransport and a loopback HTTP server."""
from __future__ import annotations

import asyncio
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest

from app.scraper.enrich import MAX_BYTES, enrich_company

FIXTURES = Path(__file__).parent / "fixtures"
HOME_HTML = (FIXTURES / "website_home.html").read_text(encoding="utf-8")
KONTAKT_HTML = (FIXTURES / "website_kontakt.html").read_text(encoding="utf-8")
ABOUT_HTML = (FIXTURES / "website_about.html").read_text(encoding="utf-8")


def _html(body: str | bytes, status: int = 200) -> httpx.Response:
    data = body.encode("utf-8") if isinstance(body, str) else body
    return httpx.Response(status, headers={"content-type": "text/html; charset=utf-8"}, content=data)


def _req_url(request: httpx.Request) -> str:
    p = request.url
    host = p.host
    netloc = f"{host}:{p.port}" if p.port else host
    return f"{p.scheme}://{netloc}{p.path or '/'}"


def _run_enrich(monkeypatch, place: dict, handler, *, allow_private: bool = True, client_kwargs=None):
    if allow_private:
        monkeypatch.setenv("ENRICH_ALLOW_PRIVATE", "1")
    else:
        monkeypatch.delenv("ENRICH_ALLOW_PRIVATE", raising=False)

    async def _go():
        transport = httpx.MockTransport(handler)
        kwargs = {"transport": transport, "follow_redirects": True, "timeout": 5.0}
        if client_kwargs:
            kwargs.update(client_kwargs)
        async with httpx.AsyncClient(**kwargs) as client:
            return await enrich_company(client, place)

    return asyncio.run(_go())


def test_enrich_full_flow_with_contact_pages(monkeypatch):
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = _req_url(request)
        requested.append(url)
        if url == "https://www.cafe-berlin.de/":
            return _html(HOME_HTML)
        if url == "https://www.cafe-berlin.de/kontakt":
            return _html(KONTAKT_HTML)
        if url == "https://www.cafe-berlin.de/about-us":
            return _html(ABOUT_HTML)
        return httpx.Response(404, text="not found")

    result = _run_enrich(monkeypatch, {"website": "www.cafe-berlin.de"}, handler)
    assert result["fetch_status"] == "ok"
    assert result["website_title"] == "Café Berlin | Specialty Coffee"
    assert result["website_description"] == "Specialty coffee roasters in Berlin Mitte."
    assert result["contact_pages"] == [
        "https://www.cafe-berlin.de/kontakt",
        "https://www.cafe-berlin.de/about-us",
    ]
    assert result["emails"] == [
        "info@cafe-berlin.de",
        "hello@cafe-berlin.de",
        "hallo@cafe-berlin.de",
        "kontakt@cafe-berlin.de",
        "chef@cafe-berlin.de",
    ]
    assert len(result["emails"]) <= 5
    assert result["socials"] == {
        "facebook": "https://www.facebook.com/cafeberlin",
        "instagram": "https://www.instagram.com/cafeberlin",
        "linkedin": "https://www.linkedin.com/company/cafe-berlin",
        "twitter": "",
        "youtube": "https://www.youtube.com/@cafeberlin",
        "tiktok": "",
    }
    # External contact page and PDF were never requested
    assert all("external" not in u and not u.endswith(".pdf") for u in requested)


def test_enrich_skips_contact_fetch_when_homepage_sufficient(monkeypatch):
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = _req_url(request)
        requested.append(url)
        if url == "https://www.good-coffee.de/":
            html = """
            <html><head><title>Good Coffee</title></head><body>
              <a href="mailto:info@good-coffee.de">info</a>
              <a href="mailto:sales@good-coffee.de">sales</a>
              <a href="https://www.facebook.com/goodcoffee">fb</a>
              <a href="https://www.instagram.com/goodcoffee">ig</a>
              <a href="/kontakt">Kontakt</a>
            </body></html>
            """
            return _html(html)
        return httpx.Response(404)

    result = _run_enrich(monkeypatch, {"website": "https://www.good-coffee.de"}, handler)
    assert result["fetch_status"] == "ok"
    assert result["contact_pages"] == []
    assert result["emails"] == ["info@good-coffee.de", "sales@good-coffee.de"]
    assert result["socials"]["facebook"] == "https://www.facebook.com/goodcoffee"
    assert result["socials"]["instagram"] == "https://www.instagram.com/goodcoffee"
    assert requested == ["https://www.good-coffee.de/"]


def test_enrich_contact_page_failure_is_ignored(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        url = _req_url(request)
        if url == "https://www.cafe-berlin.de/":
            return _html(HOME_HTML)
        if url == "https://www.cafe-berlin.de/kontakt":
            return httpx.Response(500, text="oops")
        if url == "https://www.cafe-berlin.de/about-us":
            return _html(ABOUT_HTML)
        return httpx.Response(404)

    result = _run_enrich(monkeypatch, {"website": "https://www.cafe-berlin.de/"}, handler)
    assert result["fetch_status"] == "ok"
    assert result["contact_pages"] == ["https://www.cafe-berlin.de/about-us"]
    assert "hallo@cafe-berlin.de" in result["emails"]
    assert "kontakt@cafe-berlin.de" not in result["emails"]
    assert result["website_description"] == "Specialty coffee roasters in Berlin Mitte."


def test_enrich_follows_redirect_manually(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        url = _req_url(request)
        if url == "https://www.cafe-berlin.de/":
            return httpx.Response(301, headers={"location": "/home"})
        if url == "https://www.cafe-berlin.de/home":
            return _html(HOME_HTML)
        if url == "https://www.cafe-berlin.de/kontakt":
            return _html(KONTAKT_HTML)
        if url == "https://www.cafe-berlin.de/about-us":
            return _html(ABOUT_HTML)
        return httpx.Response(404)

    result = _run_enrich(monkeypatch, {"website": "https://www.cafe-berlin.de/"}, handler)
    assert result["fetch_status"] == "ok"
    assert result["website_title"] == "Café Berlin | Specialty Coffee"
    assert "info@cafe-berlin.de" in result["emails"]


def test_enrich_no_website(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("should not request anything")

    for place in ({}, {"website": ""}, {"website": "   "}, {"website": "mailto:a@b.com"}, None):
        result = _run_enrich(monkeypatch, place, handler)
        assert result["fetch_status"] == "no_website"
        assert result["emails"] == []
        assert set(result["socials"].keys()) == {"facebook", "instagram", "linkedin", "twitter", "youtube", "tiktok"}
        assert result["contact_pages"] == []


def test_enrich_blocked_private_never_fetches(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("private URL must not be requested")

    result = _run_enrich(
        monkeypatch, {"website": "http://127.0.0.1:9/"}, handler, allow_private=False
    )
    assert result["fetch_status"] == "blocked_private"
    assert result["emails"] == []


def test_enrich_redirect_to_private_is_blocked(monkeypatch):
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(_req_url(request))
        return httpx.Response(302, headers={"location": "http://127.0.0.1/admin"})

    result = _run_enrich(
        monkeypatch, {"website": "http://93.184.216.34/"}, handler, allow_private=False
    )
    assert result["fetch_status"] == "blocked_private"
    assert requested == ["http://93.184.216.34/"]


@pytest.mark.parametrize(
    "handler,expected",
    [
        (lambda req: httpx.Response(404, text="nope"), "http_404"),
        (lambda req: httpx.Response(503, text="busy"), "http_503"),
        (lambda req: httpx.Response(200, headers={"content-type": "application/pdf"}, content=b"%PDF-1.4"), "not_html"),
        (lambda req: (_ for _ in ()).throw(httpx.ReadTimeout("read timed out", request=req)), "timeout"),
        (lambda req: (_ for _ in ()).throw(httpx.ConnectTimeout("connect timed out", request=req)), "timeout"),
        (lambda req: (_ for _ in ()).throw(RuntimeError("boom")), "error"),
    ],
)
def test_enrich_failure_statuses(monkeypatch, handler, expected):
    result = _run_enrich(monkeypatch, {"website": "https://www.example-site.de/"}, handler)
    assert result["fetch_status"] == expected
    assert result["emails"] == []
    assert result["website_title"] == ""
    assert result["contact_pages"] == []


def test_enrich_redirect_loop_returns_error(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": str(request.url)})

    result = _run_enrich(monkeypatch, {"website": "https://loop.example-site.de/"}, handler)
    assert result["fetch_status"] == "error"


def test_enrich_truncates_body_at_max_bytes(monkeypatch):
    huge = (
        "<html><head><title>Huge</title></head><body>"
        "<a href='mailto:first@big-site.de'>first</a>"
        + (" " * (MAX_BYTES + 100_000))
        + " late@big-site.de</body></html>"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return _html(huge)

    result = _run_enrich(monkeypatch, {"website": "https://www.big-site.de/"}, handler)
    assert result["fetch_status"] == "ok"
    assert "first@big-site.de" in result["emails"]
    assert "late@big-site.de" not in result["emails"]
    assert result["website_title"] == "Huge"


def test_enrich_real_local_http_server(monkeypatch):
    monkeypatch.setenv("ENRICH_ALLOW_PRIVATE", "1")
    pages = {
        "/": HOME_HTML,
        "/kontakt": KONTAKT_HTML,
        "/about-us": ABOUT_HTML,
    }

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            path = self.path.split("?", 1)[0]
            body = pages.get(path)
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

        def log_message(self, fmt, *args):  # silence server output
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    async def _go():
        async with httpx.AsyncClient(timeout=5.0) as client:
            return await enrich_company(client, {"website": f"http://127.0.0.1:{port}/"})

    try:
        result = asyncio.run(_go())
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    assert result["fetch_status"] == "ok"
    assert result["website_title"] == "Café Berlin | Specialty Coffee"
    assert "info@cafe-berlin.de" in result["emails"]
    assert "kontakt@cafe-berlin.de" in result["emails"]
    assert len(result["emails"]) <= 5
    assert result["socials"]["facebook"] == "https://www.facebook.com/cafeberlin"
    assert set(result["contact_pages"]) == {
        f"http://127.0.0.1:{port}/kontakt",
        f"http://127.0.0.1:{port}/about-us",
    }
