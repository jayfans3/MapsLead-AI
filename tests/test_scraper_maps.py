"""Offline tests for app.scraper.maps: pure helpers + real browser synthetic DOM tests."""
from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pytest

from app.scraper import maps
from app.scraper.maps import (
    PLACE_JS,
    GoogleMapsScraper,
    ScraperBlocked,
    ScraperError,
    _briefs_from_links,
    _place_from_raw,
    _parse_hours_summary,
    _parse_rating,
    _parse_reviews,
    add_query_params,
    browser_channel_candidates,
    parse_proxy,
)

FIXTURES = Path(__file__).parent / "fixtures"

PLACE_FINAL_URL = (
    "https://www.google.com/maps/place/Caf%C3%A9+Berlin/@52.5296,13.4014,17z/"
    "data=!4m6!3m5!1s0x47a84e3a:0xabcdef1234567890!8m2!3d52.5296!4d13.4014?hl=en"
)


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------
def test_parse_proxy_http_and_credentials_decoded():
    cfg = parse_proxy("http://user:p%40ss%3A1@proxy.example.com:8080")
    assert cfg == {
        "server": "http://proxy.example.com:8080",
        "username": "user",
        "password": "p@ss:1",
    }
    assert parse_proxy("proxy.example.com:3128") == {"server": "http://proxy.example.com:3128"}
    assert parse_proxy("https://proxy.example.com:443") == {"server": "https://proxy.example.com:443"}
    assert parse_proxy("socks5://proxy.example.com:1080") == {"server": "socks5://proxy.example.com:1080"}
    assert parse_proxy("socks5h://proxy.example.com:1080") == {"server": "socks5://proxy.example.com:1080"}
    assert parse_proxy(None) is None
    assert parse_proxy("   ") is None
    assert parse_proxy({"server": "http://x:1"}) == {"server": "http://x:1"}


def test_parse_proxy_errors_and_no_password_leak():
    with pytest.raises(ScraperError) as exc_info:
        parse_proxy("socks5://user:supersecret@proxy.example.com:1080")
    assert "SOCKS" in str(exc_info.value)
    assert "supersecret" not in str(exc_info.value)
    with pytest.raises(ScraperError):
        parse_proxy("ftp://proxy.example.com:21")
    with pytest.raises(ScraperError):
        parse_proxy("http://proxy.example.com")
    with pytest.raises(ScraperError):
        parse_proxy("http://:8080")
    with pytest.raises(ScraperError):
        parse_proxy("http://proxy.example.com:notaport")


def test_browser_channel_candidates(monkeypatch):
    monkeypatch.delenv("SCRAPER_BROWSER_CHANNEL", raising=False)
    assert browser_channel_candidates() == [None, "msedge", "chrome"]
    assert browser_channel_candidates("my-browser") == ["my-browser", None, "msedge", "chrome"]
    assert browser_channel_candidates("msedge") == ["msedge", None, "chrome"]
    assert browser_channel_candidates("") == [None, "msedge", "chrome"]
    assert browser_channel_candidates("  chrome  ") == ["chrome", None, "msedge"]
    monkeypatch.setenv("SCRAPER_BROWSER_CHANNEL", "chrome")
    assert browser_channel_candidates() == ["chrome", None, "msedge"]


def test_add_query_params():
    url = "https://www.google.com/maps/place/Foo/@1,2,17z/data=!4m2?hl=de&entry=ttu#frag"
    out = add_query_params(url, {"hl": "en", "gl": "de", "empty": ""})
    assert "hl=en" in out
    assert "entry=ttu" in out
    assert "gl=de" in out
    assert "empty" not in out
    assert out.endswith("#frag")
    # original URL untouched
    assert url.endswith("hl=de&entry=ttu#frag")


def test_briefs_from_links_dedupe_and_fallback_name():
    items = [
        {"href": "https://www.google.com/maps/place/X/@1,2,17z/data=!4m2!1s0xABC:0xDEF", "name": "First"},
        {"href": "https://www.google.com/maps/place/Y/@1,2,17z/data=!4m2!1s0xabc:0xdef", "name": "Dup"},
        {"href": "https://www.google.com/maps/place/No+Ftid+Place/@1,2,17z/data=!4m2", "name": ""},
        {"href": "javascript:void(0)", "name": "bad"},
        {"href": "https://www.google.com/maps/search/foo", "name": "search"},
        "not-a-dict",
    ]
    briefs = _briefs_from_links(items)
    assert len(briefs) == 2  # javascript, /maps/search/ and non-dict entries skipped
    assert briefs[0] == {
        "href": "https://www.google.com/maps/place/X/@1,2,17z/data=!4m2!1s0xABC:0xDEF",
        "name": "First",
        "place_key": "0xabc:0xdef",
    }
    assert briefs[1]["name"] == "No Ftid Place"
    assert briefs[1]["place_key"].startswith("h_")
    # Name fallback from URL when aria-label is empty
    fallback = _briefs_from_links(
        [{"href": "https://www.google.com/maps/place/Simple+Place/@1,2,17z", "name": ""}]
    )
    assert fallback[0]["name"] == "Simple Place"
    assert _briefs_from_links(None) == []
    assert _briefs_from_links({"not": "list"}) == []


def test_numeric_and_phone_parsers():
    assert _parse_rating("4.6 stars 1,234 reviews") == 4.6
    assert _parse_rating("4,5") == 4.5
    assert _parse_rating(4) == 4.0
    assert _parse_rating("") is None
    assert _parse_rating(None) is None
    assert _parse_rating("9.9") is None
    assert _parse_rating("not rated") is None

    assert _parse_reviews("(1,234)") == 1234
    assert _parse_reviews("1.234") == 1234
    assert _parse_reviews("4.6 stars 1,234 reviews") == 1234
    assert _parse_reviews("4.6 stars") is None
    assert _parse_reviews("") is None
    assert _parse_reviews(None) is None
    assert _parse_reviews(42) == 42

    assert maps._clean_phone("+49 30 123456") == "+49 30 123456"
    assert maps._clean_phone("Phone: +49 30 123456") == "+49 30 123456"
    assert maps._clean_phone("Tel: +49%2030%20123456") == "+49 30 123456"
    assert maps._clean_phone("n/a") == ""
    assert maps._strip_label("Plus code: 9F4MGCHC+XX") == "9F4MGCHC+XX"
    assert maps._strip_label("Address: Torstraße 1, Berlin") == "Torstraße 1, Berlin"


def test_parse_hours_summary():
    parsed = _parse_hours_summary("Hours: Monday: 8:00 AM–6:00 PM; Tuesday, 9:00 AM–5:00 PM")
    assert parsed == {"Monday": "8:00 AM–6:00 PM", "Tuesday": "9:00 AM–5:00 PM"}
    assert _parse_hours_summary("Monday 9 AM–5 PM; Sunday Closed") == {
        "Monday": "9 AM–5 PM",
        "Sunday": "Closed",
    }
    assert _parse_hours_summary("") == {}
    assert _parse_hours_summary("Open 24 hours") == {"Hours": "Open 24 hours"}


def test_place_from_raw_full_contract():
    raw = {
        "name": "Café Berlin",
        "category": "Coffee shop",
        "address": "Address: Torstraße 1, 10119 Berlin, Germany",
        "website": "https://www.google.com/url?q=https://www.cafe-berlin.de/?utm_source=gm&sa=t",
        "phone": "+49 30 123456",
        "rating": "4.6 stars 1,234 reviews",
        "reviews": "(1,234)",
        "price": "Price: $$",
        "plus_code": "Plus code: 9F4MGCHC+XX",
        "description": "  Specialty   coffee  ",
        "hours": {"Monday": "8:00 AM–6:00 PM", "Tuesday": "8:00 AM–6:00 PM"},
        "hours_summary": "ignored when hours present",
        "social_links": [
            "https://www.facebook.com/cafeberlin",
            "https://www.facebook.com/sharer/sharer.php?u=x",
            "https://www.instagram.com/cafeberlin/?igsh=abc",
            "https://www.youtube.com/@cafeberlin/videos",
            "https://x.com/cafeberlin/status/999",
            "https://x.com/cafeberlin",
        ],
    }
    brief = {"href": "https://www.google.com/maps/place/X/data=!4m2", "name": "Brief Name", "place_key": "h_old"}
    place = _place_from_raw(brief, raw, PLACE_FINAL_URL, "coffee shops in Berlin")
    assert place["place_key"] == "0x47a84e3a:0xabcdef1234567890"
    assert place["name"] == "Café Berlin"
    assert place["category"] == "Coffee shop"
    assert place["industry"] == ""
    assert place["positioning"] == ""
    assert place["ai_opportunities"] == []
    assert place["address"] == "Torstraße 1, 10119 Berlin, Germany"
    assert place["website"] == "https://www.cafe-berlin.de/?utm_source=gm"
    assert place["phone"] == "+49 30 123456"
    assert place["emails"] == []
    assert place["rating"] == 4.6
    assert place["reviews"] == 1234
    assert place["price"] == "$$"
    assert place["plus_code"] == "9F4MGCHC+XX"
    assert place["description"] == "Specialty coffee"
    assert place["hours"] == {"Monday": "8:00 AM–6:00 PM", "Tuesday": "8:00 AM–6:00 PM"}
    assert place["facebook"] == "https://www.facebook.com/cafeberlin"
    assert place["instagram"] == "https://www.instagram.com/cafeberlin"
    assert place["youtube"] == "https://www.youtube.com/@cafeberlin"
    assert place["twitter"] == "https://x.com/cafeberlin"
    assert place["linkedin"] == ""
    assert place["tiktok"] == ""
    assert place["latitude"] == 52.5296
    assert place["longitude"] == 13.4014
    assert place["maps_url"] == (
        "https://www.google.com/maps/place/Caf%C3%A9+Berlin/@52.5296,13.4014,17z"
    )
    assert place["source_query"] == "coffee shops in Berlin"
    assert place["is_demo"] == 0
    assert place["analyzed_by"] == ""
    assert place["extra"] == {}


def test_place_from_raw_fallbacks_and_minimal():
    brief = {"href": "https://www.google.com/maps/place/Foo/@10.5,20.25,17z", "name": "", "place_key": ""}
    place = _place_from_raw(brief, {"hours_summary": "Monday: 9 AM–5 PM"}, "", "query")
    assert place["name"] == "Foo"
    assert place["latitude"] == 10.5 and place["longitude"] == 20.25
    assert place["hours"] == {"Monday": "9 AM–5 PM"}
    assert place["rating"] is None and place["reviews"] is None
    assert place["website"] == ""
    assert place["place_key"].startswith("h_")
    assert place["maps_url"] == "https://www.google.com/maps/place/Foo/@10.5,20.25,17z"
    assert place["source_query"] == "query"

    # Empty raw never crashes and keeps defaults
    place2 = _place_from_raw({}, None, "https://www.google.com/maps/place/Bar/data=!4m2", "q")
    assert place2["name"] == "Bar"
    assert place2["hours"] == {}
    assert place2["extra"] == {}
    assert isinstance(place2["ai_opportunities"], list)


def test_fallback_place():
    scraper = GoogleMapsScraper()
    href = (
        "https://www.google.com/maps/place/Caf%C3%A9+Berlin/@52.5296,13.4014,17z/"
        "data=!4m6!3m5!1s0x47a84e3a:0xabcdef1234567890!8m2!3d52.5296!4d13.4014"
    )
    place = scraper.fallback_place({"href": href, "name": "Café Berlin", "place_key": "0x47a84e3a:0xabcdef1234567890"}, "q")
    assert place["place_key"] == "0x47a84e3a:0xabcdef1234567890"
    assert place["name"] == "Café Berlin"
    assert place["latitude"] == 52.5296 and place["longitude"] == 13.4014
    assert place["maps_url"] == "https://www.google.com/maps/place/Caf%C3%A9+Berlin/@52.5296,13.4014,17z"
    assert place["source_query"] == "q"
    assert place["is_demo"] == 0
    assert place["emails"] == []
    assert place["extra"] == {}
    # Name derived from URL when brief has none on a hash-only URL
    place2 = scraper.fallback_place({"href": "https://www.google.com/maps/place/Simple+Place/@1,2,17z"}, "q2")
    assert place2["name"] == "Simple Place"
    assert place2["place_key"].startswith("h_")
    assert place2["latitude"] == 1.0 and place2["longitude"] == 2.0


def test_constructor_rejects_bad_socks_proxy():
    with pytest.raises(ScraperError) as exc_info:
        GoogleMapsScraper(proxy="socks5://u:topsecret@127.0.0.1:1080")
    assert "topsecret" not in str(exc_info.value)


def test_requires_context_before_use():
    async def _go():
        scraper = GoogleMapsScraper()
        with pytest.raises(ScraperError):
            await scraper.search_briefs("coffee", 5)
        with pytest.raises(ScraperError):
            await scraper.fetch_place({"href": "https://www.google.com/maps/place/X"}, "q")

    asyncio.run(_go())


# ---------------------------------------------------------------------------
# Real browser tests (local Edge/Chrome, synthetic DOM only — no network)
# ---------------------------------------------------------------------------
def _load_fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def test_real_browser_synthetic_dom_extraction():
    place_html = _load_fixture("place_panel.html")
    minimal_html = _load_fixture("place_panel_minimal.html")
    feed_html = _load_fixture("feed.html")
    consent_html = _load_fixture("consent_dialog.html")
    blocked_html = _load_fixture("blocked.html")

    logs: list[tuple[str, str]] = []

    async def log(msg, level="info"):
        logs.append((level, msg))

    async def scenario():
        try:
            async with GoogleMapsScraper(log=log) as scraper:
                assert scraper.channel_used in ("msedge", "chrome", "chromium")
                page = scraper.page
                assert page is not None

                # ---- PLACE_JS on full synthetic panel ----
                await page.set_content(place_html)
                raw = await page.evaluate(PLACE_JS)
                assert raw["name"] == "Café Berlin"
                assert raw["category"] == "Coffee shop"
                assert raw["address"] == "Torstraße 1, 10119 Berlin, Germany"
                assert raw["website"] == "https://www.cafe-berlin.de/?utm_source=googlemaps"
                assert raw["phone"] == "+49 30 123456"
                assert "4.6" in raw["rating"]
                assert raw["reviews"] == "(1,234)"
                assert raw["price"] == "$$"
                assert raw["plus_code"] == "9F4MGCHC+XX"
                assert raw["hours"] == {
                    "Monday": "8:00 AM–6:00 PM",
                    "Tuesday": "8:00 AM–6:00 PM",
                    "Sunday": "Closed",
                }
                assert raw["description"] == "Specialty coffee roasted in Berlin Mitte."
                assert any("facebook.com/cafeberlin" in u for u in raw["social_links"])
                assert any("youtube.com/@cafeberlin" in u for u in raw["social_links"])

                place = _place_from_raw(
                    {"href": PLACE_FINAL_URL, "name": "Café Berlin", "place_key": "brief-key"},
                    raw,
                    PLACE_FINAL_URL,
                    "coffee shops in Berlin",
                )
                assert place["place_key"] == "0x47a84e3a:0xabcdef1234567890"
                assert place["rating"] == 4.6
                assert place["reviews"] == 1234
                assert place["website"] == "https://www.cafe-berlin.de/?utm_source=googlemaps"
                assert place["latitude"] == 52.5296 and place["longitude"] == 13.4014
                assert place["facebook"] == "https://www.facebook.com/cafeberlin"
                assert place["instagram"] == "https://www.instagram.com/cafeberlin"
                assert place["youtube"] == "https://www.youtube.com/@cafeberlin"
                assert place["twitter"] == "https://x.com/cafeberlin"
                assert place["maps_url"] == (
                    "https://www.google.com/maps/place/Caf%C3%A9+Berlin/@52.5296,13.4014,17z"
                )

                # Normal page is not considered blocked
                await scraper._check_blocked()

                # ---- Minimal synthetic panel: fallbacks ----
                await page.set_content(minimal_html)
                raw_min = await page.evaluate(PLACE_JS)
                assert raw_min["name"] == "Minimal Place"
                assert raw_min["hours"] == {}
                assert "Hours" in raw_min["hours_summary"]
                assert raw_min["description"] == "Meta only description"
                place_min = _place_from_raw({"href": ""}, raw_min, "", "q")
                assert place_min["hours"] == {"Monday": "9 AM–5 PM", "Tuesday": "9 AM–5 PM"}

                # Empty document: PLACE_JS must not crash
                await page.set_content("<html><body></body></html>")
                raw_empty = await page.evaluate(PLACE_JS)
                assert raw_empty["name"] == ""
                assert raw_empty["hours"] == {}
                assert raw_empty["social_links"] == []

                # ---- Feed briefs extraction + dedupe + end marker ----
                await page.set_content(feed_html)
                briefs = await scraper._collect_briefs(page)
                assert len(briefs) == 3
                assert briefs[0]["name"] == "Café Berlin"
                assert briefs[0]["place_key"] == "0x47a84e3a:0xabcdef1234567890"
                assert briefs[1]["name"] == "Coffee Roasters"
                assert briefs[1]["place_key"] == "0x47a84e99:0x1111222233334444"
                assert briefs[2]["name"] == "No Ftid Place"
                assert briefs[2]["place_key"].startswith("h_")
                assert await scraper._feed_end(page) is True
                # Scroll JS should be a harmless no-op / not throw
                info = await page.evaluate(maps._SCROLL_FEED_JS)
                assert info["feed"] is True

                await page.set_content("<html><body><p>no feed</p></body></html>")
                assert await scraper._collect_briefs(page) == []
                assert await scraper._feed_end(page) is False

                # ---- Consent dialog: reject is preferred over accept ----
                await page.set_content(consent_html)
                await scraper._handle_consent()
                assert await page.evaluate("() => window.__clicked") == "reject"
                assert await page.locator("#dialog").count() == 0

                # Only accept button available
                await page.set_content(
                    '<div role="dialog"><button onclick="window.__accepted=true; this.parentElement.remove()">Accept all</button></div>'
                )
                await scraper._handle_consent()
                assert await page.evaluate("() => !!window.__accepted") is True

                # ---- Blocked detection ----
                await page.set_content(blocked_html)
                with pytest.raises(ScraperBlocked):
                    await scraper._check_blocked()

                await page.set_content(
                    '<html><body><p>unusual traffic from your network</p></body></html>'
                )
                with pytest.raises(ScraperBlocked):
                    await scraper._check_blocked()

            # resources released in __aexit__
            assert scraper.page is None
            assert scraper._context is None
            assert scraper._browser is None
        except ScraperError as exc:
            if "无法启动浏览器" in str(exc) or "未安装 playwright" in str(exc):
                pytest.skip(f"no local browser available: {exc}")
            raise

    asyncio.run(scenario())
    assert any(level == "info" and "浏览器已启动" in msg for level, msg in logs)
    assert any("consent" in msg for _, msg in logs)
