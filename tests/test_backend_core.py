"""Backend tests (AI rules, demo data, exporter, manager, API) using an isolated temp data dir."""
from __future__ import annotations

import asyncio
import csv
import io
import json
import time

import pytest


@pytest.fixture()
def isolated(tmp_path, monkeypatch):
    """Redirect app data paths to tmp_path so data/ is never touched."""
    monkeypatch.setenv("MAPS_DATA_DIR", str(tmp_path))
    for name in ("LLM_BASE_URL", "LLM_MODEL", "LLM_API_KEY"):
        monkeypatch.delenv(name, raising=False)

    import app.config as config
    import app.db as db

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "app.db")
    monkeypatch.setattr(config, "SETTINGS_PATH", tmp_path / "settings.json")
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "app.db")
    db.init_db()
    yield tmp_path


# ---------------------------------------------------------------- demo data

def test_demo_data_contract():
    from app import demo_data

    assert demo_data.demo_queries() == [
        "coffee shops in Berlin, Germany",
        "dental clinics in Sydney, Australia",
        "plumbing services in Austin, Texas, USA",
    ]
    places = demo_data.all_demo_places()
    assert len(places) == 12
    keys = [p["place_key"] for p in places]
    assert len(set(keys)) == 12
    required = {
        "place_key", "name", "category", "industry", "description", "positioning",
        "ai_opportunities", "phone", "website", "emails", "facebook", "instagram",
        "linkedin", "twitter", "youtube", "tiktok", "address", "rating", "reviews",
        "price", "hours", "latitude", "longitude", "plus_code", "maps_url",
        "source_query", "is_demo", "analyzed_by", "extra",
    }
    for p in places:
        assert required <= set(p), p["name"]
        assert p["is_demo"] == 1
        assert p["analyzed_by"] == demo_data.DEMO_ANALYZED_BY
        assert p["industry"] and p["description"] and p["positioning"]
        assert 3 <= len(p["ai_opportunities"]) <= 4
        assert isinstance(p["emails"], list) and p["emails"]
        assert p["phone"].startswith("+")
        assert p["website"].startswith("https://") and ".example" in p["website"]
        socials = [p[k] for k in ("facebook", "instagram", "linkedin", "twitter", "youtube", "tiktok") if p[k]]
        assert len(socials) >= 2, p["name"]
        assert isinstance(p["hours"], dict) and len(p["hours"]) == 7
        assert isinstance(p["rating"], float) and isinstance(p["reviews"], int)
        assert isinstance(p["latitude"], float) and isinstance(p["longitude"], float)
        assert p["plus_code"] and p["maps_url"].startswith("https://www.google.com/maps")
        assert p["source_query"] in demo_data.demo_queries()
    # deep copies are independent
    places[0]["name"] = "mutated"
    assert demo_data.all_demo_places()[0]["name"] != "mutated"


# ---------------------------------------------------------------- AI heuristics

@pytest.mark.parametrize(
    "category,expected",
    [
        ("Coffee shop", "咖啡/餐饮"),
        ("Bakery", "咖啡/餐饮"),
        ("Orthodontist", "牙科/正畸"),
        ("Dental clinic", "牙科/正畸"),
        ("Plumber", "管道/水电/本地服务"),
        ("Leak detection service", "管道/水电/本地服务"),
        ("Hotel", "酒店"),
        ("Beauty salon", "美业"),
        ("Gym", "健身"),
        ("Lawyer", "法律"),
        ("Real estate agency", "房产"),
        ("Auto repair shop", "汽修"),
        ("Clothing store", "零售"),
        ("Pet grooming", "本地服务 · Pet grooming"),
    ],
)
def test_heuristic_industry_mapping(category, expected):
    from app.ai import analyze_company_heuristic

    res = analyze_company_heuristic({"name": "X", "category": category})
    assert res["industry"] == expected
    assert res["analyzed_by"] == "本地规则"
    assert 3 <= len(res["ai_opportunities"]) <= 4
    assert res["description"] and res["positioning"]


def test_heuristic_signals_and_description():
    from app.ai import analyze_company_heuristic

    place = {
        "name": "No Site Dental",
        "category": "Dental clinic",
        "address": "1 King Street, Sydney NSW 2000, Australia",
        "source_query": "dental clinics in Sydney, Australia",
        "rating": 4.9,
        "reviews": 850,
        "website": "",
        "emails": [],
        "facebook": "",
        "instagram": "",
        "extra": {},
    }
    res = analyze_company_heuristic(place)
    assert res["industry"] == "牙科/正畸"
    assert "Sydney" in res["description"]
    assert "Sydney" in res["positioning"]
    joined = "\n".join(res["ai_opportunities"])
    assert "官网" in joined
    assert "评论" in joined
    assert len(res["ai_opportunities"]) == 4

    existing = dict(place, description="官网原始英文简介：Family dental care since 2005.")
    res2 = analyze_company_heuristic(existing)
    assert res2["description"] == existing["description"]

    # existing website_description in extra is preserved when description empty
    place3 = dict(place, extra={"website_description": "Website intro text."})
    assert analyze_company_heuristic(place3)["description"] == "Website intro text."

    full = {
        "name": "Full Presence Ortho",
        "category": "Orthodontist",
        "source_query": "dental clinics in Sydney, Australia",
        "rating": 4.8,
        "reviews": 320,
        "website": "https://x.example",
        "emails": ["a@x.example"],
        "facebook": "https://facebook.com/x",
        "instagram": "https://instagram.com/x",
        "extra": {},
    }
    res3 = analyze_company_heuristic(full)
    assert "官网、邮箱与社媒渠道齐全" in res3["positioning"]
    assert 3 <= len(res3["ai_opportunities"]) <= 4


# ---------------------------------------------------------------- LLM logic

def test_llm_parse_and_retry_without_response_format(monkeypatch):
    from app import ai

    assert ai._parse_llm_json('```json\n{"industry":"咖啡/餐饮"}\n```')["industry"] == "咖啡/餐饮"
    assert ai._parse_llm_json('prefix {"a": 1} suffix') == {"a": 1}

    calls = []

    class FakeResp:
        def __init__(self, status_code, payload):
            self.status_code = status_code
            self._payload = payload
            self.text = json.dumps(payload, ensure_ascii=False)

        def json(self):
            return self._payload

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, headers=None, **kwargs):
            payload = kwargs.get("json")
            calls.append(dict(payload))
            if "response_format" in payload:
                return FakeResp(400, {"error": "response_format unsupported"})
            content = (
                "```json\n"
                + json.dumps(
                    {
                        "industry": "牙科/正畸",
                        "description": "中文公司介绍。",
                        "positioning": "中文公司定位。",
                        "ai_opportunities": ["机会一", "机会二", "机会三"],
                    },
                    ensure_ascii=False,
                )
                + "\n```"
            )
            return FakeResp(200, {"choices": [{"message": {"content": content}}]})

    monkeypatch.setattr(ai.httpx, "AsyncClient", FakeClient)
    place = {"name": "Smile", "category": "Dental clinic", "source_query": "dental clinics in Sydney, Australia"}
    res = asyncio.run(
        ai.analyze_company(place, {"base_url": "https://api.example/v1", "model": "fake-model", "api_key": "sk-secret-123456"})
    )
    assert res["analyzed_by"] == "AI 大模型 · fake-model"
    assert res["industry"] == "牙科/正畸"
    assert res["ai_opportunities"] == ["机会一", "机会二", "机会三"]
    assert len(calls) == 2
    assert "response_format" in calls[0] and "response_format" not in calls[1]


def test_llm_fallback_and_test_llm_without_key(monkeypatch):
    from app import ai

    ok, msg = asyncio.run(ai.test_llm({"base_url": "https://api.example/v1", "model": "m", "api_key": ""}))
    assert ok is False and "API Key" in msg

    place = {"name": "Fallback Cafe", "category": "Cafe", "source_query": "coffee shops in Berlin, Germany"}
    secret = "sk-test-secret-abcdef"
    res = asyncio.run(
        ai.analyze_company(place, {"base_url": "http://127.0.0.1:9/v1", "model": "m", "api_key": secret})
    )
    assert res["analyzed_by"] == "本地规则"
    assert res["industry"] == "咖啡/餐饮"
    assert secret not in json.dumps(res, ensure_ascii=False)

    ok2, msg2 = asyncio.run(
        ai.test_llm({"base_url": "http://127.0.0.1:9/v1", "model": "m", "api_key": secret})
    )
    assert ok2 is False
    assert secret not in msg2


# ---------------------------------------------------------------- exporter

def test_exporter_formats_and_injection():
    from openpyxl import load_workbook

    from app import demo_data, exporter

    places = demo_data.all_demo_places()
    csv_bytes = exporter.export_csv(places)
    assert csv_bytes.startswith(b"\xef\xbb\xbf")
    rows = list(csv.reader(io.StringIO(csv_bytes.decode("utf-8-sig"))))
    assert rows[0] == exporter.EXPORT_HEADERS
    assert len(rows) == 13
    assert len(exporter.EXPORT_HEADERS) == 28
    assert exporter.EXPORT_HEADERS[:8] == [
        "公司名称", "行业", "Google Maps 类目", "公司介绍", "公司定位",
        "AI 可解决的问题", "电话", "邮箱",
    ]
    idx = {h: i for i, h in enumerate(rows[0])}
    assert rows[1][idx["数据来源"]] == "演示数据（虚构示例）"
    assert rows[1][idx["分析方式"]] == demo_data.DEMO_ANALYZED_BY
    assert rows[1][idx["AI 可解决的问题"]].startswith("1. ")
    assert "\n2. " in rows[1][idx["AI 可解决的问题"]]
    assert "Monday: " in rows[1][idx["营业时间"]]

    wb = load_workbook(io.BytesIO(exporter.export_xlsx(places)))
    ws = wb.active
    assert ws.max_row == 13
    assert ws.max_column == 28
    assert [ws.cell(row=1, column=c).value for c in range(1, 29)] == exporter.EXPORT_HEADERS
    assert ws.freeze_panes == "A2"
    assert ws.auto_filter.ref == "A1:AB13"
    assert isinstance(ws.cell(row=2, column=idx["评分"] + 1).value, float)
    assert isinstance(ws.cell(row=2, column=idx["评论数"] + 1).value, int)
    assert ws.cell(row=2, column=idx["纬度"] + 1).number_format == "0.000000"
    assert ws.cell(row=2, column=idx["行业"] + 1).value == "咖啡/餐饮"

    data = json.loads(exporter.export_json(places).decode("utf-8"))
    assert len(data) == 12
    first = data[0]
    assert isinstance(first["ai_opportunities"], list) and isinstance(first["emails"], list)
    assert isinstance(first["hours"], dict) and isinstance(first["extra"], dict)
    assert first["is_demo"] == 1
    assert "公司名称" not in first and first["name"] == "Nordhain Coffee Roasters"

    dangerous = [{
        "name": "=cmd|' /C calc'!A0",
        "industry": "+SUM(A1:A2)",
        "category": "@evil",
        "description": "-2+3",
        "positioning": "normal",
        "ai_opportunities": ["=1+1"],
        "phone": "+1 512-555-0142",
        "emails": ["=a@b.example"],
        "website": "-https://x.example",
        "rating": 4.5,
        "reviews": 10,
        "latitude": -97.75,
        "longitude": 30.2,
        "hours": {},
        "is_demo": 0,
        "analyzed_by": "本地规则",
        "created_at": "",
    }]
    csv_rows = list(csv.reader(io.StringIO(exporter.export_csv(dangerous).decode("utf-8-sig"))))
    r = csv_rows[1]
    assert r[0].startswith("'=")
    assert r[1].startswith("'+")
    assert r[2].startswith("'@")
    assert r[3].startswith("'-")
    assert r[5] == "1. =1+1"  # 以数字序号开头，Excel 不会当作公式
    assert r[6] == "+1 512-555-0142"  # pure phone pattern stays intact
    assert r[7].startswith("'=")
    assert r[8].startswith("'-")
    assert r[16] == "4.5" and r[20] == "-97.750000"

    wb2 = load_workbook(io.BytesIO(exporter.export_xlsx(dangerous)))
    ws2 = wb2.active
    for col in (1, 2, 3, 4, 6, 8, 9):
        cell = ws2.cell(row=2, column=col)
        assert cell.data_type == "s", (col, cell.value, cell.data_type)
    assert all(c.data_type != "f" for row in ws2.iter_rows() for c in row)
    assert ws2.cell(row=2, column=7).value == "+1 512-555-0142"
    assert ws2.cell(row=2, column=17).value == 4.5
    assert ws2.cell(row=2, column=26).value == "Google Maps"


# ---------------------------------------------------------------- manager

def test_manager_empty_start_manual_demo_cancel_and_live(isolated, monkeypatch):
    from app.config import save_settings

    save_settings({"base_url": "https://qa.invalid/v1", "model": "qa", "api_key": ""})
    monkeypatch.setenv("MAPS_DEMO_SPEED", "0.03")
    from app import db
    from app.demo_data import demo_queries
    from app.manager import TaskManager

    async def run():
        manager = TaskManager()
        await manager.start()
        try:
            assert db.list_tasks() == []

            # demo task
            task = db.create_task("demo test", "demo", {"queries": demo_queries()}, 3)
            await manager.submit(task["id"])
            t = None
            for _ in range(300):
                t = db.get_task(task["id"])
                if t["status"] in ("completed", "failed", "cancelled"):
                    break
                await asyncio.sleep(0.02)
            assert t["status"] == "completed", t
            assert t["results_count"] == 12 and t["email_count"] == 12
            assert t["mode"] == "demo"
            assert all(r["is_demo"] == 1 for r in db.get_results(task["id"]))
            assert t["done_queries"] == 3 and t["ai_done_count"] == 12 and t["enriched_count"] == 12
            assert t["progress"] == 100 and t["finished_at"]
            assert len(db.get_logs(task["id"])) > 5

            # cancel running demo, keeping partial results
            manager.demo_speed = 0.45
            task2 = db.create_task("cancel test", "demo", {"queries": demo_queries()}, 3)
            await manager.submit(task2["id"])
            for _ in range(200):
                cur = db.get_task(task2["id"])
                if cur["status"] == "running" and cur["results_count"] >= 1:
                    break
                await asyncio.sleep(0.01)
            await manager.cancel(task2["id"])
            cur = None
            for _ in range(200):
                cur = db.get_task(task2["id"])
                if cur["status"] == "cancelled":
                    break
                await asyncio.sleep(0.01)
            assert cur["status"] == "cancelled", cur
            assert cur["finished_at"] and 1 <= cur["results_count"] < 12
            assert "已保留" in cur["message"]

            # live flow with fake scraper / enrich modules
            class FakeBlocked(Exception):
                pass

            class FakeScraper:
                def __init__(self, log=None, check_cancel=None, headless=True, proxy=None, hl="en", gl=""):
                    self.log = log
                    self.proxy = proxy

                async def __aenter__(self):
                    return self

                async def __aexit__(self, *args):
                    return False

                async def search_briefs(self, query, max_results):
                    if "fail" in query:
                        raise FakeBlocked("captcha")
                    return [
                        {"href": "https://maps.google.com/?cid=1", "name": "Alpha Dental", "place_key": "pk1"},
                        {"href": "https://maps.google.com/?cid=2", "name": "Beta Dental", "place_key": "pk2"},
                    ]

                async def fetch_place(self, brief, query):
                    return {
                        "place_key": brief["place_key"],
                        "name": brief["name"],
                        "category": "Dental clinic",
                        "address": "1 King Street, Sydney NSW 2000, Australia",
                        "rating": 4.8,
                        "reviews": 120,
                        "phone": "+61 2 5550 0000",
                        "website": f"https://{brief['place_key']}.example",
                        "hours": {"Monday": "9:00 AM–5:00 PM"},
                    }

                def fallback_place(self, brief, query):
                    return {"place_key": brief["place_key"], "name": brief["name"]}

            async def fake_enrich(client, place):
                await asyncio.sleep(0)
                return {
                    "emails": [f"info@{place['place_key']}.example"],
                    "socials": {
                        "facebook": "https://facebook.com/x",
                        "instagram": "https://instagram.com/x",
                        "linkedin": "", "twitter": "", "youtube": "", "tiktok": "",
                    },
                    "website_title": "Title",
                    "website_description": "Desc",
                    "fetch_status": "ok",
                    "contact_pages": [],
                }

            monkeypatch.setattr(TaskManager, "_load_scraper_maps", lambda self: (FakeScraper, FakeBlocked, Exception))
            monkeypatch.setattr(TaskManager, "_load_enrich", lambda self: fake_enrich)
            live_params = {
                "queries": ["dentists in Sydney"],
                "max_results": 5,
                "enrich": True,
                "headless": True,
                "concurrency": 2,
                "hl": "en",
                "gl": "",
                "proxy": None,
            }
            live = db.create_task("live test", "live", live_params, 1)
            await manager.submit(live["id"], proxy=None)
            lt = None
            for _ in range(300):
                lt = db.get_task(live["id"])
                if lt["status"] in ("completed", "failed", "cancelled"):
                    break
                await asyncio.sleep(0.02)
            assert lt["status"] == "completed", lt
            results = db.get_results(live["id"])
            assert len(results) == 2
            assert {r["place_key"] for r in results} == {"pk1", "pk2"}
            assert all(r["task_id"] == live["id"] for r in results)
            for r in results:
                assert r["industry"] == "牙科/正畸"
                assert r["analyzed_by"] == "本地规则"
                assert r["emails"] == [f"info@{r['place_key']}.example"]
                assert r["facebook"] == "https://facebook.com/x"
                assert r["extra"]["website_title"] == "Title"
                assert 3 <= len(r["ai_opportunities"]) <= 4
                assert r["is_demo"] == 0
                assert r["source_query"] == "dentists in Sydney"
            assert lt["places_found"] == 2 and lt["enriched_count"] == 2 and lt["ai_done_count"] == 2
            assert lt["results_count"] == 2 and lt["email_count"] == 2

            # all queries blocked -> failed with clear reason
            blocked = db.create_task("blocked", "live", dict(live_params, queries=["fail test"]), 1)
            await manager.submit(blocked["id"])
            bt = None
            for _ in range(200):
                bt = db.get_task(blocked["id"])
                if bt["status"] in ("completed", "failed", "cancelled"):
                    break
                await asyncio.sleep(0.02)
            assert bt["status"] == "failed", bt
            assert bt["results_count"] == 0 and db.get_results(blocked["id"]) == []
            assert bt["error"] and "拦截" in bt["error"]

            # scraper module missing -> failed with clear error
            def _missing(self):
                raise RuntimeError("抓取模块尚未就绪：无法导入 app/scraper/maps.py")

            monkeypatch.setattr(TaskManager, "_load_scraper_maps", _missing)
            missing = db.create_task("missing", "live", dict(live_params, queries=["dentists"]), 1)
            await manager.submit(missing["id"])
            mt = None
            for _ in range(200):
                mt = db.get_task(missing["id"])
                if mt["status"] in ("completed", "failed", "cancelled"):
                    break
                await asyncio.sleep(0.02)
            assert mt["status"] == "failed" and "尚未就绪" in (mt["error"] or "")
        finally:
            await manager.stop()

    asyncio.run(run())


# ---------------------------------------------------------------- API

def test_legacy_env_key_stays_on_deepseek(isolated, monkeypatch):
    from app.config import load_settings

    # A pre-migration key must never inherit the new provider's endpoint.
    monkeypatch.setenv("LLM_API_KEY", "fake-legacy-key")
    settings = load_settings()
    assert settings["base_url"] == "https://api.deepseek.com/v1"
    assert settings["model"] == "deepseek-chat"
    assert settings["api_key"] == "fake-legacy-key"


def test_api_end_to_end(isolated, monkeypatch):
    from fastapi.testclient import TestClient

    import app.main as main
    from app.manager import TaskManager

    monkeypatch.setenv("MAPS_DEMO_SPEED", "0.03")
    monkeypatch.setattr(main, "_probe_google", lambda timeout=3.0: False)
    monkeypatch.setattr(main, "_probe_google_proxy", lambda timeout=3.0: False)
    main.reset_google_cache()

    def _missing_scraper(self):
        raise RuntimeError("抓取模块尚未就绪：无法导入 app/scraper/maps.py（测试模拟）")

    monkeypatch.setattr(TaskManager, "_load_scraper_maps", _missing_scraper)

    from app.exporter import EXPORT_HEADERS

    with TestClient(main.app) as client:
        # health
        h = client.get("/api/health")
        assert h.status_code == 200
        hd = h.json()
        assert hd["app"] == "MapsLead AI" and hd["version"]
        assert hd["google_reachable"] is False
        assert hd["google_proxy_reachable"] is False
        assert hd["llm_configured"] is True
        assert hd["llm_model"] == "deepseek-v4.1-flash"
        assert hd["llm_engine_label"] == "AI 大模型 · deepseek-v4.1-flash"

        # index (placeholder or frontend)
        idx = client.get("/")
        assert idx.status_code == 200

        assert client.get("/api/tasks").json()["tasks"] == []

        # settings: masking + keep + clear
        s = client.get("/api/settings").json()
        assert s["configured"] is True and s["api_key_masked"] == ""
        assert s["base_url"] == "http://10.210.33.99:8000/v1"
        assert s["model"] == "deepseek-v4.1-flash"
        secret = "sk-test-1234567890"
        s2 = client.put("/api/settings", json={
            "base_url": "https://api.deepseek.com/v1", "api_key": secret, "model": "deepseek-chat",
        }).json()
        assert s2["configured"] is True
        assert s2["model"] == "deepseek-chat"
        assert s2["api_key_masked"] == "sk-t…7890"
        assert secret not in json.dumps(s2)
        # empty api_key keeps existing value
        s3 = client.put("/api/settings", json={"api_key": ""}).json()
        assert s3["configured"] is True and s3["api_key_masked"] == "sk-t…7890"
        # clear_key clears
        s4 = client.put("/api/settings", json={"clear_key": True, "base_url": "https://api.deepseek.com/v1"}).json()
        assert s4["configured"] is False and s4["api_key_masked"] == ""

        # test LLM without key -> ok False
        tr = client.post("/api/settings/test").json()
        assert tr["ok"] is False and isinstance(tr["latency_ms"], int) and "API Key" in tr["message"]

        # task validation: no queries -> 400
        bad = client.post("/api/tasks", json={"keywords": [], "locations": [], "queries": []})
        assert bad.status_code == 400
        assert "搜索词" in bad.json()["detail"]

        # live task params validation: keywords x locations
        live = client.post(
            "/api/tasks",
            json={"keywords": ["coffee shop"], "locations": ["Berlin"], "proxy": "http://user:pass@127.0.0.1:8080"},
        )
        assert live.status_code == 201
        lj = live.json()
        assert lj["mode"] == "live"
        assert lj["params"]["queries"] == ["coffee shop in Berlin"]
        assert lj["params"]["proxy"] == "http://user:***@127.0.0.1:8080"
        assert "pass" not in json.dumps(lj["params"])
        # it will fail quickly because scraper modules are missing (or fail with scraper error)
        for _ in range(300):
            lj2 = client.get(f"/api/tasks/{lj['id']}").json()
            if lj2["status"] in ("completed", "failed", "cancelled"):
                break
            time.sleep(0.02)
        assert lj2["status"] == "failed"
        assert "尚未就绪" in (lj2["error"] or "")
        assert client.delete(f"/api/tasks/{lj['id']}").json() == {"ok": True}
        assert client.get(f"/api/tasks/{lj['id']}").status_code == 404

        # demo task: create -> complete -> results -> export -> delete
        created = client.post("/api/tasks", json={"demo": True})
        assert created.status_code == 201
        tid = created.json()["id"]
        assert created.json()["mode"] == "demo"
        final = None
        for _ in range(400):
            final = client.get(f"/api/tasks/{tid}").json()
            if final["status"] in ("completed", "failed", "cancelled"):
                break
            time.sleep(0.02)
        assert final["status"] == "completed", final
        assert final["results_count"] == 12 and final["email_count"] == 12
        assert final["progress"] == 100

        logs = client.get(f"/api/tasks/{tid}/logs?limit=50").json()["logs"]
        assert logs and {"id", "ts", "level", "message"} <= set(logs[0])

        page = client.get(f"/api/tasks/{tid}/results?limit=5&offset=0").json()
        assert page["total"] == 12 and len(page["items"]) == 5 and page["limit"] == 5
        item = page["items"][0]
        assert isinstance(item["emails"], list) and isinstance(item["ai_opportunities"], list)
        assert isinstance(item["hours"], dict) and isinstance(item["extra"], dict)
        assert "id" in item and item["task_id"] == tid
        q = client.get(f"/api/tasks/{tid}/results?q=Nordhain").json()
        assert q["total"] == 1 and q["items"][0]["name"] == "Nordhain Coffee Roasters"

        # exports
        for fmt in ("csv", "xlsx", "json"):
            resp = client.get(f"/api/tasks/{tid}/export?format={fmt}")
            assert resp.status_code == 200, fmt
            assert f'filename="mapslead_{tid}.{fmt}"' in resp.headers["content-disposition"]
            assert resp.headers["content-disposition"].startswith("attachment;")
            if fmt == "csv":
                raw = resp.content
                assert raw.startswith(b"\xef\xbb\xbf")
                rows = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"))))
                assert rows[0] == EXPORT_HEADERS and len(rows) == 13
            elif fmt == "xlsx":
                from openpyxl import load_workbook

                ws = load_workbook(io.BytesIO(resp.content)).active
                assert ws.max_row == 13
                assert [ws.cell(row=1, column=c).value for c in range(1, 29)] == EXPORT_HEADERS
            else:
                data = json.loads(resp.content.decode("utf-8"))
                assert len(data) == 12 and isinstance(data[0]["hours"], dict)
        assert client.get(f"/api/tasks/{tid}/export?format=pdf").status_code == 400
        assert client.get("/api/tasks/nope/export?format=csv").status_code == 404

        # delete completed task
        assert client.delete(f"/api/tasks/{tid}").json() == {"ok": True}
        assert client.get(f"/api/tasks/{tid}").status_code == 404
        assert client.get(f"/api/tasks/{tid}/results").status_code == 404
        assert client.get(f"/api/tasks/{tid}/logs").status_code == 404
        assert client.post("/api/tasks/nope/cancel").status_code == 404
        assert client.delete("/api/tasks/nope").status_code == 404

        # cancel + 409 delete while running
        manager = client.app.state.manager
        manager.demo_speed = 0.5
        running = client.post("/api/tasks", json={"demo": True}).json()["id"]
        for _ in range(200):
            cur = client.get(f"/api/tasks/{running}").json()
            if cur["status"] == "running":
                break
            time.sleep(0.02)
        d = client.delete(f"/api/tasks/{running}")
        assert d.status_code == 409
        c = client.post(f"/api/tasks/{running}/cancel")
        assert c.status_code == 200
        cur = None
        for _ in range(200):
            cur = client.get(f"/api/tasks/{running}").json()
            if cur["status"] == "cancelled":
                break
            time.sleep(0.02)
        assert cur["status"] == "cancelled"
        assert client.delete(f"/api/tasks/{running}").json() == {"ok": True}
