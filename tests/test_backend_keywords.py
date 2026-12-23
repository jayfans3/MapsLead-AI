"""离线测试：行业关键词发现（Google 搜索建议 + 本地兜底 + 专业工具链接）。"""
from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
import pytest
from fastapi.testclient import TestClient

API = "/api/auto-send/keywords"


@pytest.fixture
def client(monkeypatch):
    with TemporaryDirectory() as folder:
        monkeypatch.setenv("MAPS_DATA_DIR", folder)
        monkeypatch.setenv("NO_PROXY", "*")
        from app import config, db

        for module in (config, db):
            monkeypatch.setattr(module, "DATA_DIR", Path(folder))
            monkeypatch.setattr(module, "DB_PATH", Path(folder) / "app.db")
        monkeypatch.setattr(config, "SETTINGS_PATH", Path(folder) / "settings.json")
        monkeypatch.setattr(config, "MAIL_ACCOUNTS_PATH", Path(folder) / "mail_accounts.json")
        from app.main import app

        with TestClient(app) as api:
            yield api


def test_parse_suggest_and_local_fallback_shapes():
    from app import keywords

    payload = '["牙科", ["牙科医院", "牙科诊所", " 牙科医院 ", 123, "dental clinic"]]'
    assert keywords.parse_suggest(payload) == ["牙科医院", "牙科诊所", "dental clinic"]
    assert keywords.parse_suggest("not-json") == []
    assert keywords.parse_suggest('{"unexpected": true}') == []
    assert keywords.parse_suggest("[]") == []

    assert keywords.resolve_locale("牙科") == ("zh-CN", "cn")
    assert keywords.resolve_locale("dental clinic") == ("en", "us")
    assert keywords.resolve_locale("牙科", "en", "us") == ("en", "us")

    zh = keywords.local_suggestions("牙科")
    assert zh[0] == "牙科" and "牙科公司" in zh and "牙科服务" in zh
    en = keywords.local_suggestions("dental clinic")
    assert en[0] == "dental clinic" and "dental clinic services" in en and "dental clinic near me" in en

    links = {link["key"]: link for link in keywords.tool_links("dental clinic", "en")}
    assert set(links) == {"google_search", "keyword_planner", "google_trends", "search_console"}
    assert "keyword=dental+clinic" in links["keyword_planner"]["url"]
    assert links["keyword_planner"]["url"].startswith("https://ads.google.com/")
    assert links["google_trends"]["url"].startswith("https://trends.google.com/")
    assert links["search_console"]["url"] == "https://search.google.com/search-console"


def test_keywords_endpoint_uses_google_suggest(client, monkeypatch):
    from app import keywords

    seen: list[tuple[str, str, str]] = []

    async def fake_fetch(query, *, hl, gl, **_):
        seen.append((query, hl, gl))
        return ["牙科医院", "牙科诊所", "牙科 英文"]

    monkeypatch.setattr(keywords, "fetch_google_suggest", fake_fetch)
    resp = client.get(API, params={"q": "  牙科  "})
    assert resp.status_code == 200
    data = resp.json()
    assert seen == [("牙科", "zh-CN", "cn")]
    assert data["source"] == "google" and data["query"] == "牙科"
    assert data["keywords"] == ["牙科医院", "牙科诊所", "牙科 英文"]
    assert "Google 搜索建议" in data["note"]
    assert any("keyword_planner" == link["key"] and "广告" not in link["label"] for link in data["links"])
    assert any(link["label"] == "Google Ads 关键词规划师" for link in data["links"])

    async def fake_en(query, *, hl, gl, **_):
        seen.append((query, hl, gl))
        return ["dental clinic marketing"]

    monkeypatch.setattr(keywords, "fetch_google_suggest", fake_en)
    data_en = client.get(API, params={"q": "dental clinic"}).json()
    assert seen[-1] == ("dental clinic", "en", "us")
    assert data_en["hl"] == "en" and data_en["gl"] == "us"
    assert data_en["source"] == "google"
    assert data_en["keywords"] == ["dental clinic marketing"]


def test_keywords_endpoint_falls_back_when_google_unreachable(client, monkeypatch):
    from app import keywords

    async def boom(*args, **kwargs):
        raise httpx.ConnectTimeout("blocked")

    monkeypatch.setattr(keywords, "fetch_google_suggest", boom)
    resp = client.get(API, params={"q": "烘焙"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["source"] == "local"
    assert data["keywords"][0] == "烘焙" and "烘焙公司" in data["keywords"]
    assert "ConnectTimeout" in data["note"] and "本地扩展词" in data["note"]
    assert data["links"]  # 离线也给出专业工具直达链接


def test_keywords_endpoint_validates_query(client):
    assert client.get(API).status_code == 422
    assert client.get(API, params={"q": ""}).status_code == 422
    assert client.get(API, params={"q": "x" * 81}).status_code == 422
