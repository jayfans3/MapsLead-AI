"""Offline unit tests for app.scraper.utils pure helpers."""
from __future__ import annotations

import socket
from pathlib import Path
from urllib.parse import quote_plus

import pytest

from app.scraper import utils

FIXTURES = Path(__file__).parent / "fixtures"


def _cfemail_encode(email: str, key: int = 0x1C) -> str:
    return format(key, "02x") + "".join(format(ord(ch) ^ key, "02x") for ch in email)


# ---------------------------------------------------------------------------
# URL / coords / place key / canonical
# ---------------------------------------------------------------------------
def test_build_search_url():
    assert utils.build_search_url("coffee shops in Berlin, Germany") == (
        "https://www.google.com/maps/search/coffee+shops+in+Berlin%2C+Germany?hl=en"
    )
    assert utils.build_search_url("dentist", hl="de", gl="de") == (
        "https://www.google.com/maps/search/dentist?hl=de&gl=de"
    )
    assert utils.build_search_url("", hl="en", gl="") == "https://www.google.com/maps/search/?hl=en"


def test_extract_coords_prefers_ftid_over_at():
    url = (
        "https://www.google.com/maps/place/Cafe/@1.1,2.2,17z/"
        "data=!4m6!3m5!1s0x47a84e3a:0xabc!8m2!3d52.5123!4d13.4050"
    )
    assert utils.extract_coords_from_url(url) == (52.5123, 13.4050)


def test_extract_coords_fallback_at_and_invalid():
    url = "https://www.google.com/maps/place/X/@52.5,13.4,17z/data=!4m2"
    assert utils.extract_coords_from_url(url) == (52.5, 13.4)
    assert utils.extract_coords_from_url("https://www.google.com/maps/search/foo") == (None, None)
    assert utils.extract_coords_from_url("") == (None, None)
    # Out-of-range coordinates are rejected
    assert utils.extract_coords_from_url("https://maps/place/X/@999,999,17z") == (None, None)
    assert utils.extract_coords_from_url(None) == (None, None)


def test_extract_place_key_from_ftid_and_fallback_hash():
    url = (
        "https://www.google.com/maps/place/X/@52.5,13.4,17z/"
        "data=!4m6!3m5!1s0x47A84E3A:0xABCDEF!8m2!3d52.5!4d13.4?hl=en"
    )
    key = utils.extract_place_key_from_url(url)
    assert key == "0x47a84e3a:0xabcdef"
    # Query params change must not change the fallback hash
    u1 = "https://www.google.com/maps/place/Cafe+Berlin/@52.5,13.4,17z/data=!4m2?hl=en"
    u2 = "https://www.google.com/maps/place/Cafe+Berlin/@52.5,13.4,17z/data=!4m2?hl=de"
    k1, k2 = utils.extract_place_key_from_url(u1), utils.extract_place_key_from_url(u2)
    assert k1 == k2
    assert k1 and k1.startswith("h_")
    # Name-path only (no coords) stable
    u3 = "https://www.google.com/maps/place/Some+Place/data=!4m2"
    u4 = "https://www.google.com/maps/place/Some+Place/data=!9m9"
    assert utils.extract_place_key_from_url(u3) == utils.extract_place_key_from_url(u4)
    # Never empty
    assert utils.extract_place_key_from_url("")
    assert utils.extract_place_key_from_url("not a maps url")


def test_canonical_maps_url():
    url = (
        "https://www.google.com/maps/place/Cafe+Berlin/@52.5296,13.4014,17z/"
        "data=!4m6!3m5!1s0x47a84e3a:0xabc!8m2!3d52.5296!4d13.4014?hl=en"
    )
    assert utils.canonical_maps_url(url) == (
        "https://www.google.com/maps/place/Cafe+Berlin/@52.5296,13.4014,17z"
    )
    assert utils.canonical_maps_url("https://www.google.com/maps/place/Foo") == (
        "https://www.google.com/maps/place/Foo"
    )
    assert utils.canonical_maps_url("") == ""


# ---------------------------------------------------------------------------
# Website / domain / queries
# ---------------------------------------------------------------------------
def test_normalize_website():
    assert utils.normalize_website("  www.Example.com/path?x=1#frag  ") == (
        "https://www.example.com/path?x=1"
    )
    assert utils.normalize_website("//foo.co.uk/a") == "https://foo.co.uk/a"
    assert utils.normalize_website(
        "https://www.google.com/url?q=https://foo.co.uk/a&sa=t"
    ) == "https://foo.co.uk/a"
    assert utils.normalize_website("https://www.google.com/url?q=https%3A%2F%2Fbar.de%2F") == (
        "https://bar.de/"
    )
    assert utils.normalize_website("example.org") == "https://example.org"
    assert utils.normalize_website("http://example.org:8080/x") == "http://example.org:8080/x"
    assert utils.normalize_website("https://example.org:443/x") == "https://example.org/x"
    for bad in ("", "   ", None, "mailto:a@b.com", "javascript:alert(1)", "ftp://example.com",
                "not a url", "tel:+12345", "http://", "https://user:pass@example.com/"):
        assert utils.normalize_website(bad) == "", f"expected invalid: {bad!r}"


def test_domain_of_and_registered_domain():
    assert utils.domain_of("https://www.Sub.Foo.co.uk/x") == "sub.foo.co.uk"
    assert utils.domain_of("WWW.Example.COM") == "example.com"
    assert utils.domain_of("") == ""
    assert utils.registered_domain("www.shop.foo.co.uk") == "foo.co.uk"
    assert utils.registered_domain("shop.foo.com.au") == "foo.com.au"
    assert utils.registered_domain("a.b.example.com.br") == "example.com.br"
    assert utils.registered_domain("a.b.com") == "b.com"
    assert utils.registered_domain("localhost") == "localhost"
    assert utils.registered_domain("127.0.0.1") == "127.0.0.1"
    assert utils.registered_domain("https://www.foo.co.uk/path") == "foo.co.uk"
    assert utils.registered_domain("") == ""


def test_build_queries():
    assert utils.build_queries(["coffee shops", "dentist"], ["Berlin, Germany", "Paris"], []) == [
        "coffee shops in Berlin, Germany",
        "coffee shops in Paris",
        "dentist in Berlin, Germany",
        "dentist in Paris",
    ]
    assert utils.build_queries(["coffee shops", "dentist"], [], []) == ["coffee shops", "dentist"]
    # Explicit queries win over keywords/locations
    assert utils.build_queries(["kw"], ["loc"], ["a in b", "c"]) == ["a in b", "c"]
    # Dedup (case-insensitive) + strip empties
    assert utils.build_queries(["Coffee", "coffee", " ", "tea"], [], []) == ["Coffee", "tea"]
    assert utils.build_queries([], [], []) == []
    assert utils.build_queries(["kw"], [], ["  ", ""]) == ["kw"]
    # Max 100
    kws = [f"kw{i}" for i in range(60)]
    locs = [f"loc{i}" for i in range(10)]
    assert len(utils.build_queries(kws, locs, [])) == 100
    # String inputs with newlines supported
    assert utils.build_queries("coffee\ndentist", "Berlin\nParis", [])[:2] == [
        "coffee in Berlin",
        "coffee in Paris",
    ]


# ---------------------------------------------------------------------------
# Emails
# ---------------------------------------------------------------------------
def test_extract_emails_sources_and_obfuscation():
    cf = _cfemail_encode("cfmail@example.org")
    html = f"""
      <a href="mailto:Info@Cafe-Berlin.DE?subject=Hi">mail</a>
      <p>Plain: sales@cafe-berlin.de</p>
      <p>Obfuscated: support [at] cafe-berlin [dot] de</p>
      <p>Full-width: hello（at）cafe-berlin（dot）de</p>
      <p>Plain words: presse at cafe-berlin dot de</p>
      <p>Encoded: <span data-cfemail="{cf}"></span></p>
      <p>URL-encoded: team%40cafe-berlin.de</p>
    """
    emails = utils.extract_emails_from_html(html)
    for expected in (
        "info@cafe-berlin.de",
        "sales@cafe-berlin.de",
        "support@cafe-berlin.de",
        "hello@cafe-berlin.de",
    ):
        assert expected in emails, f"missing {expected}: {emails}"
    # All sources parsed (before the 5-item cap)
    all_ranked = utils.rank_emails(
        [
            "info@cafe-berlin.de", "sales@cafe-berlin.de", "support@cafe-berlin.de",
            "hello@cafe-berlin.de", "presse@cafe-berlin.de", "team@cafe-berlin.de",
        ]
    )
    assert len(emails) == 5
    assert set(emails) <= set(all_ranked)
    # cfmail@example.org is filtered as example.* placeholder
    assert "cfmail@example.org" not in emails
    # Role ordering: info first
    assert emails[0] == "info@cafe-berlin.de"
    # Separate check for the "words at/dot" obfuscation and cfemail decoding
    plain = utils.extract_emails_from_html(
        f'<p>presse at cafe-berlin dot de</p><span data-cfemail="{_cfemail_encode("hallo@cafe-berlin.de")}"></span>'
    )
    assert "presse@cafe-berlin.de" in plain
    assert "hallo@cafe-berlin.de" in plain


def test_extract_emails_filters_junk_and_limits_five():
    html = """
      <a href="mailto:noreply@good.com">x</a>
      <a href="mailto:postmaster@good.com">x</a>
      <a href="mailto:abuse@good.com">x</a>
      <a href="mailto:mailer-daemon@good.com">x</a>
      <a href="mailto:no-reply@good.com">x</a>
      <a href="mailto:icon@2x.png">x</a>
      <a href="mailto:logo@3x.jpg">x</a>
      <a href="mailto:thing@o1.ingest.sentry.io">x</a>
      <a href="mailto:abc@sentry-next.wixpress.com">x</a>
      <a href="mailto:abc@wixpress.com">x</a>
      <a href="mailto:abcdef1234567890abcdef@good.com">x</a>
      <a href="mailto:user@example.com">x</a>
      <a href="mailto:name@yourdomain.com">x</a>
      <a href="mailto:real@good.com">x</a>
      <a href="mailto:real@good.com">x</a>
    """
    emails = utils.extract_emails_from_html(html)
    assert emails == ["real@good.com"]
    for junk in (
        "noreply@good.com", "postmaster@good.com", "abuse@good.com", "mailer-daemon@good.com",
        "icon@2x.png", "logo@3x.jpg", "thing@o1.ingest.sentry.io", "abc@sentry-next.wixpress.com",
        "abcdef1234567890abcdef@good.com", "user@example.com", "name@yourdomain.com",
    ):
        assert utils.is_junk_email(junk), junk


def test_extract_emails_role_and_domain_ranking_caps_at_five():
    html = """
      <p>zoe@other-mail.com, info@other-mail.com</p>
      <p>ceo@cafe-berlin.de, info@cafe-berlin.de, kontakt@cafe-berlin.de,
         hello@cafe-berlin.de, sales@cafe-berlin.de, support@cafe-berlin.de, admin@cafe-berlin.de</p>
    """
    emails = utils.extract_emails_from_html(html, preferred_domain="www.cafe-berlin.de")
    assert len(emails) == 5
    assert all(e.endswith("@cafe-berlin.de") for e in emails)
    assert emails[:5] == [
        "info@cafe-berlin.de",
        "hello@cafe-berlin.de",
        "kontakt@cafe-berlin.de",
        "sales@cafe-berlin.de",
        "support@cafe-berlin.de",
    ]
    # Without preferred domain, role order still holds
    ranked = utils.rank_emails(
        ["zoe@foo.com", "info@bar.com", "ceo@baz.com", "info2@bar.com", "contact@bar.com"]
    )
    assert ranked[:3] == ["info@bar.com", "info2@bar.com", "contact@bar.com"]


# ---------------------------------------------------------------------------
# Socials
# ---------------------------------------------------------------------------
def test_extract_socials_excludes_noise_and_normalizes():
    html = """
      <a href="https://www.facebook.com/cafeberlin/about">fb</a>
      <a href="https://www.facebook.com/sharer/sharer.php?u=x">share</a>
      <a href="https://www.facebook.com/plugins/like.php?href=x">plugin</a>
      <a href="https://www.facebook.com/cafeberlin/videos">videos</a>
      <a href="https://www.facebook.com/login.php">login</a>
      <a href="https://www.instagram.com/cafeberlin/?igsh=abc">ig</a>
      <a href="https://www.instagram.com/p/XYZ123/">post</a>
      <a href="https://www.instagram.com/explore/tags/coffee/">tag</a>
      <a href="https://www.linkedin.com/in/someone">personal</a>
      <a href="https://www.linkedin.com/company/cafe-berlin/about/">company</a>
      <a href="https://www.linkedin.com/shareArticle?url=x">share</a>
      <a href="https://www.youtube.com/watch?v=abc">video</a>
      <a href="https://www.youtube.com/embed/abc">embed</a>
      <a href="https://www.youtube.com/@cafeberlin/videos">yt</a>
      <a href="https://www.youtube.com/shorts/abc">short</a>
      <a href="https://youtu.be/abc">short</a>
      <a href="https://x.com/cafeberlin/status/123">status</a>
      <a href="https://twitter.com/cafeberlin">tw</a>
      <a href="https://twitter.com/intent/tweet?text=hi">tweet</a>
      <a href="https://twitter.com/home">home</a>
      <a href="https://www.tiktok.com/@cafeberlin?lang=en">tt</a>
      <a href="https://www.tiktok.com/tag/coffee">tag</a>
      <a href="https://www.tiktok.com/@cafeberlin/video/123">vid</a>
    """
    socials = utils.extract_socials_from_html(html, "https://cafe-berlin.de")
    assert set(socials.keys()) == {"facebook", "instagram", "linkedin", "twitter", "youtube", "tiktok"}
    assert socials["facebook"] == "https://www.facebook.com/cafeberlin"
    assert socials["instagram"] == "https://www.instagram.com/cafeberlin"
    assert socials["linkedin"] == "https://www.linkedin.com/company/cafe-berlin"
    assert socials["youtube"] == "https://www.youtube.com/@cafeberlin"
    assert socials["twitter"] == "https://x.com/cafeberlin"
    assert socials["tiktok"] == "https://www.tiktok.com/@cafeberlin"


def test_extract_socials_empty_and_google_redirect():
    socials = utils.extract_socials_from_html("<p>no socials</p>")
    assert socials == {k: "" for k in utils.SOCIAL_KEYS}
    html = (
        '<a href="https://www.google.com/url?q=https://www.facebook.com/pages/Cafe-Berlin/123456789">fb</a>'
        '<a href="//instagram.com/cafeberlin/">ig</a>'
        '<a href="https://www.youtube.com/channel/UC1234567890abcdefghijklmn">yt</a>'
    )
    socials = utils.extract_socials_from_html(html, "https://www.cafe-berlin.de/")
    assert socials["facebook"] == "https://www.facebook.com/pages/Cafe-Berlin/123456789"
    assert socials["instagram"] == "https://www.instagram.com/cafeberlin"
    assert socials["youtube"] == "https://www.youtube.com/channel/UC1234567890abcdefghijklmn"


# ---------------------------------------------------------------------------
# parse_html / find_contact_links
# ---------------------------------------------------------------------------
def test_parse_html_fixture_homepage():
    home = (FIXTURES / "website_home.html").read_text(encoding="utf-8")
    parsed = utils.parse_html(home, "https://www.cafe-berlin.de/")
    assert parsed["title"] == "Café Berlin | Specialty Coffee"
    assert parsed["description"] == "Specialty coffee roasters in Berlin Mitte."
    assert parsed["emails"] and "info@cafe-berlin.de" in parsed["emails"]
    assert "noreply@cafe-berlin.de" not in parsed["emails"]
    assert "icon@2x.png" not in parsed["emails"]
    assert parsed["socials"]["facebook"] == "https://www.facebook.com/cafeberlin"
    assert parsed["socials"]["instagram"] == ""
    # links absolute and deduped, fragments/mailto skipped
    assert "https://www.cafe-berlin.de/kontakt" in parsed["links"]
    assert all(not str(u).startswith(("#", "mailto:")) for u in parsed["links"])
    # anchor text preserved via str subclass
    kontakt = [u for u in parsed["links"] if u == "https://www.cafe-berlin.de/kontakt"][0]
    assert getattr(kontakt, "text", "") == "Kontakt"


def test_parse_html_fallbacks():
    assert utils.parse_html("", "") == {
        "title": "",
        "description": "",
        "emails": [],
        "socials": {k: "" for k in utils.SOCIAL_KEYS},
        "links": [],
    }
    html = (
        '<html><head><meta property="og:title" content="OG Title">'
        '<meta property="og:description" content="OG Desc"></head><body></body></html>'
    )
    parsed = utils.parse_html(html, "https://foo.de")
    assert parsed["title"] == "OG Title"
    assert parsed["description"] == "OG Desc"


def test_find_contact_links_same_site_priority_and_limit():
    links = [
        "https://www.cafe-berlin.de/",
        "https://www.cafe-berlin.de/about-us",
        "https://www.cafe-berlin.de/kontakt",
        "https://www.cafe-berlin.de/files/menu.pdf",
        "https://external.example.com/contact",
        "https://www.cafe-berlin.de/#contact",
        "https://www.cafe-berlin.de/blog/news",
        "https://www.cafe-berlin.de/impressum",
        "https://www.cafe-berlin.de/contact-us",
        "https://shop.cafe-berlin.de/contact",
    ]
    found = utils.find_contact_links(links, "https://www.cafe-berlin.de/", limit=3)
    # contact-like pages first (same registered domain, subdomain allowed)
    assert found == [
        "https://www.cafe-berlin.de/kontakt",
        "https://www.cafe-berlin.de/contact-us",
        "https://shop.cafe-berlin.de/contact",
    ]
    # limit respected, no external/pdf/anchors
    all_found = utils.find_contact_links(links, "https://www.cafe-berlin.de/", limit=10)
    assert len(all_found) == 5
    assert "https://www.cafe-berlin.de/about-us" in all_found
    assert "https://www.cafe-berlin.de/impressum" in all_found
    assert not any("external" in u or u.endswith(".pdf") or "#" in u for u in all_found)
    assert utils.find_contact_links(links, "https://www.cafe-berlin.de/", limit=0) == []


def test_find_contact_links_uses_anchor_text_and_multilang():
    links = [
        ("https://www.foo.com/pages/12345", "Contact Us"),
        ("https://www.foo.com/pages/999", "About Us"),
        ("https://www.foo.com/p/contacts", "Get in touch"),
        {"url": "https://www.foo.com/unternehmen/kontakt", "text": "Kontakt"},
        ("https://www.foo.com/help", "关于我们"),
    ]
    found = utils.find_contact_links(links, "https://www.foo.com/", limit=4)
    assert found[0] == "https://www.foo.com/pages/12345"
    assert "https://www.foo.com/p/contacts" in found
    assert "https://www.foo.com/unternehmen/kontakt" in found
    # Chinese anchor text (about-type page)
    found_all = utils.find_contact_links(links, "https://www.foo.com/", limit=10)
    assert len(found) == 4
    assert "https://www.foo.com/help" in found
    assert "https://www.foo.com/pages/999" in found_all
    assert len(found_all) == 5
    # No contact-like links (substring inside another word must not match)
    assert utils.find_contact_links(
        ["https://www.foo.com/products", "https://www.foo.com/blog"],
        "https://www.foo.com/",
    ) == []
    assert utils.find_contact_links(
        ["https://www.foo.com/contactless-payment", "https://www.foo.com/roundabout"],
        "https://www.foo.com/",
    ) == []
    assert utils.find_contact_links(
        ["https://www.foo.com/get-in-touch", "https://www.foo.com/contact_us"],
        "https://www.foo.com/",
    ) == ["https://www.foo.com/get-in-touch", "https://www.foo.com/contact_us"]


# ---------------------------------------------------------------------------
# SSRF guard
# ---------------------------------------------------------------------------
def test_is_public_http_url_literals(monkeypatch):
    monkeypatch.delenv("ENRICH_ALLOW_PRIVATE", raising=False)
    assert utils.is_public_http_url("http://93.184.216.34/") is True
    assert utils.is_public_http_url("https://8.8.8.8/path") is True
    for bad in (
        "http://127.0.0.1/",
        "http://10.0.0.1/",
        "http://172.16.0.1/",
        "http://192.168.1.1/",
        "http://169.254.169.254/latest/meta-data",
        "http://0.0.0.0/",
        "http://100.64.0.1/",
        "http://[::1]/",
        "http://[::ffff:127.0.0.1]/",
        "http://[fc00::1]/",
        "http://[fe80::1]/",
        "ftp://93.184.216.34/",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "http:///nohost",
        "",
        "http://exa mple.com/",
    ):
        assert utils.is_public_http_url(bad) is False, bad


def test_is_public_http_url_dns_behavior(monkeypatch):
    monkeypatch.delenv("ENRICH_ALLOW_PRIVATE", raising=False)

    real_getaddrinfo = socket.getaddrinfo

    def fake_public(host, port, *args, **kwargs):
        if host == "public.test":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]
        if host == "mixed.test":
            return [
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port)),
            ]
        if host == "private.test":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.1.2.3", port))]
        if host == "fail.test":
            raise socket.gaierror("name resolution failed")
        return real_getaddrinfo(host, port, *args, **kwargs)

    monkeypatch.setattr(utils.socket, "getaddrinfo", fake_public)
    assert utils.is_public_http_url("https://public.test/") is True
    assert utils.is_public_http_url("https://mixed.test/") is False
    assert utils.is_public_http_url("https://private.test/") is False
    assert utils.is_public_http_url("https://fail.test/") is False


def test_is_public_http_url_allow_private_env(monkeypatch):
    monkeypatch.setenv("ENRICH_ALLOW_PRIVATE", "1")
    assert utils.is_public_http_url("http://127.0.0.1:8123/") is True
    assert utils.is_public_http_url("http://localhost:8000/") is True
    assert utils.is_public_http_url("ftp://127.0.0.1/") is False
    assert utils.is_public_http_url("http:///nohost") is False
