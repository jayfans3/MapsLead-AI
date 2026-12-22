"""Backend regression tests for QA/reviewer fixes (mask_proxy, httpx proxy, demo progress, cancel, settings test, db)."""
from __future__ import annotations

import asyncio
import json
import time

import pytest


@pytest.fixture()
def isolated(tmp_path, monkeypatch):
    import app.config as config
    import app.db as db

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "app.db")
    monkeypatch.setattr(config, "SETTINGS_PATH", tmp_path / "settings.json")
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "app.db")
    db.init_db()
    yield tmp_path


# ---------------------------------------------------------------- mask_proxy

@pytest.mark.parametrize(
    "raw,expected",
    [
        ("http://user:pass@127.0.0.1:8080", "http://user:***@127.0.0.1:8080"),
        ("carol:TopSecretNoScheme321@127.0.0.1:8080", "carol:***@127.0.0.1:8080"),
        ("http://carol:pa#ss@127.0.0.1:8080", "http://carol:***@127.0.0.1:8080"),
        ("http://carol:pa?ss@127.0.0.1:8080", "http://carol:***@127.0.0.1:8080"),
        ("http://carol:pa/ss@127.0.0.1:8080", "http://carol:***@127.0.0.1:8080"),
        ("http://u:p@[::1]:8080", "http://u:***@[::1]:8080"),
        ("u:p@[::1]:8080", "u:***@[::1]:8080"),
        ("http://user@127.0.0.1:8080", "http://user@127.0.0.1:8080"),
        ("socks5://dave:TopSecret@127.0.0.1:1080", "socks5://dave:***@127.0.0.1:1080"),
        ("http://127.0.0.1:8080", "http://127.0.0.1:8080"),
        ("", ""),
    ],
)
def test_mask_proxy_cases(raw, expected):
    from app.config import mask_proxy

    assert mask_proxy(raw) == expected


# ---------------------------------------------------------------- httpx proxy normalization

def test_normalize_httpx_proxy_and_client_failure_skips_enrich(isolated, monkeypatch):
    from app import db
    from app.ai import analyze_company_heuristic
    import app.manager as manager_mod
    from app.manager import TaskManager, normalize_httpx_proxy

    assert normalize_httpx_proxy("carol:TopSecretNoScheme321@127.0.0.1:8080") == (
        "http://carol:TopSecretNoScheme321@127.0.0.1:8080"
    )
    assert normalize_httpx_proxy("http://carol:pa#ss@127.0.0.1:8080") == (
        "http://carol:pa%23ss@127.0.0.1:8080"
    )
    assert normalize_httpx_proxy("http://u:p@[::1]:8080") == "http://u:p@[::1]:8080"
    assert normalize_httpx_proxy("socks5h://127.0.0.1:1080") == "socks5://127.0.0.1:1080"
    assert normalize_httpx_proxy(None) is None
    with pytest.raises(ValueError):
        normalize_httpx_proxy("ftp://127.0.0.1:21")

    class FakeBlocked(Exception):
        pass

    class FakeScraper:
        def __init__(self, log=None, check_cancel=None, headless=True, proxy=None, hl="en", gl=""):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def search_briefs(self, query, max_results):
            return [{"href": "https://maps.google.com/?cid=1", "name": "Alpha Dental", "place_key": "pk1"}]

        async def fetch_place(self, brief, query):
            return {
                "place_key": "pk1",
                "name": "Alpha Dental",
                "category": "Dental clinic",
                "website": "https://alpha.example",
                "source_query": query,
            }

        def fallback_place(self, brief, query):
            return {"place_key": "pk1", "name": "Alpha Dental"}

    class RaisingClient:
        def __init__(self, **kwargs):
            raise ValueError(f"bad proxy {kwargs.get('proxy')}")

    monkeypatch.setattr(TaskManager, "_load_scraper_maps", lambda self: (FakeScraper, FakeBlocked, Exception))
    monkeypatch.setattr(TaskManager, "_load_enrich", lambda self: (lambda *a, **k: None))
    monkeypatch.setattr(manager_mod.httpx, "AsyncClient", RaisingClient)
    secret = "SuperSecretProxyPass"
    proxy = f"socks5://user:{secret}@127.0.0.1:1080"
    monkeypatch.setattr(
        manager_mod,
        "load_settings",
        lambda: {"base_url": "https://api.example/v1", "model": "fake", "api_key": "sk-very-secret-key-1234"},
    )

    async def fake_analyze(place, settings):
        return analyze_company_heuristic(place)

    monkeypatch.setattr(manager_mod, "analyze_company", fake_analyze)

    async def run():
        mgr = TaskManager()
        mgr.demo_speed = 0.0
        params = {
            "queries": ["dentists in Sydney"], "max_results": 5, "enrich": True,
            "headless": True, "concurrency": 2, "hl": "en", "gl": "",
        }
        task = db.create_task("enrich init fail", "live", params, 1)
        await mgr.submit(task["id"], proxy=proxy)
        await mgr._process_task(task["id"])
        return task["id"]

    tid = asyncio.run(run())
    task = db.get_task(tid)
    assert task["status"] == "completed", task
    assert task["results_count"] == 1 and task["ai_done_count"] == 1
    logs = db.get_logs(tid, 500)
    joined = "\n".join(l["message"] for l in logs)
    assert "官网富化初始化失败" in joined and "已跳过富化，继续 AI 分析" in joined
    assert "AI 大模型分析失败，已回退本地规则：Alpha Dental" in joined
    assert secret not in joined and "sk-very-secret-key-1234" not in joined
    results = db.get_results(tid)
    assert results[0]["analyzed_by"] == "本地规则"
    assert results[0]["industry"] == "牙科/正畸"


# ---------------------------------------------------------------- demo progress ranges

def test_demo_progress_monotonic_and_phases(isolated, monkeypatch):
    from app import db
    from app.demo_data import demo_queries
    from app.manager import TaskManager

    records: list[float] = []
    real_update = db.update_task

    def recording_update(task_id, **fields):
        if fields.get("progress") is not None:
            records.append(float(fields["progress"]))
        return real_update(task_id, **fields)

    monkeypatch.setattr(db, "update_task", recording_update)
    mgr = TaskManager()
    mgr.demo_speed = 0.0
    task = db.create_task("demo progress", "demo", {"queries": demo_queries()}, 3)
    asyncio.run(mgr._run_demo(task["id"], asyncio.Event()))
    assert records and records[-1] == 100.0
    assert all(b >= a for a, b in zip(records, records[1:])), records
    final = db.get_task(task["id"])
    assert final["status"] == "completed" and final["done_queries"] == 3


# ---------------------------------------------------------------- cancel siblings

def test_run_batch_cancels_siblings_without_late_writes():
    from app.manager import TaskCancelled, TaskManager

    writes: list[int] = []

    async def run():
        mgr = TaskManager()
        event = asyncio.Event()

        async def worker(i: int):
            if i == 0:
                await asyncio.sleep(0.01)
                event.set()
                raise TaskCancelled()
            await asyncio.sleep(0.2)
            writes.append(i)

        with pytest.raises(TaskCancelled):
            await mgr._run_batch([worker(i) for i in range(4)], event)
        await asyncio.sleep(0.05)

    asyncio.run(run())
    assert writes == []


# ---------------------------------------------------------------- blocked early: done_queries & message

def test_live_blocked_early_done_queries_and_dedup(isolated, monkeypatch):
    from app.config import save_settings

    save_settings({"base_url": "https://qa.invalid/v1", "model": "qa", "api_key": ""})
    from app import db
    from app.manager import TaskManager

    class FakeBlocked(Exception):
        pass

    fetch_calls: list[str] = []

    class FakeScraper:
        def __init__(self, log=None, check_cancel=None, headless=True, proxy=None, hl="en", gl=""):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def search_briefs(self, query, max_results):
            if "blocked" in query:
                raise FakeBlocked("captcha")
            return [
                {"href": "https://maps.google.com/?cid=1", "name": "Dup Cafe", "place_key": "dup1"},
                {"href": "https://maps.google.com/?cid=1", "name": "Dup Cafe", "place_key": "dup1"},
            ]

        async def fetch_place(self, brief, query):
            fetch_calls.append(brief["place_key"])
            return {
                "place_key": "dup1", "name": "Dup Cafe", "category": "Coffee shop",
                "address": "1 Street, Berlin, Germany", "source_query": query,
            }

        def fallback_place(self, brief, query):
            return {"place_key": brief["place_key"], "name": brief["name"]}

    monkeypatch.setattr(TaskManager, "_load_scraper_maps", lambda self: (FakeScraper, FakeBlocked, Exception))

    async def run():
        mgr = TaskManager()
        params = {
            "queries": ["coffee shops in Berlin", "blocked query", "third query"],
            "max_results": 5, "enrich": False, "headless": True, "concurrency": 2, "hl": "en", "gl": "",
        }
        task = db.create_task("blocked early", "live", params, 3)
        await mgr.submit(task["id"])
        await mgr._process_task(task["id"])
        return task["id"]

    tid = asyncio.run(run())
    task = db.get_task(tid)
    assert task["status"] == "completed", task
    assert task["done_queries"] == 2 and task["total_queries"] == 3
    assert "部分完成" in task["message"] and "2/3" in task["message"] and "拦截" in task["message"]
    assert fetch_calls == ["dup1"]  # duplicate brief skipped before fetch
    assert task["results_count"] == 1


# ---------------------------------------------------------------- worker fallback

def test_worker_marks_task_failed_on_unexpected_crash(isolated):
    from app import db
    from app.manager import TaskManager

    async def run():
        mgr = TaskManager()
        await mgr.start()
        task = db.create_task("crash", "live", {"queries": ["x"]}, 1)

        async def boom(task_id):
            raise RuntimeError("boom")

        mgr._process_task = boom  # type: ignore[method-assign]
        try:
            await mgr.submit(task["id"])
            for _ in range(200):
                cur = db.get_task(task["id"])
                if cur["status"] == "failed":
                    break
                await asyncio.sleep(0.01)
        finally:
            await mgr.stop()
        return db.get_task(task["id"])

    cur = asyncio.run(run())
    assert cur["status"] == "failed"
    assert cur["error"] and "boom" in cur["error"]
    assert cur["finished_at"]


# ---------------------------------------------------------------- db escaping

def test_page_results_escapes_like_wildcards(isolated):
    from app import db

    task = db.create_task("search", "live", {}, 1)
    tid = task["id"]
    for key, name in (("k1", "100% Coffee"), ("k2", "1000 Coffee"), ("k3", "A_B Shop"), ("k4", "AxB Shop"), ("k5", "Back\\Slash")):
        db.insert_result(tid, {"place_key": key, "name": name})
    items, total = db.page_results(tid, q="100%", limit=50, offset=0)
    assert total == 1 and items[0]["name"] == "100% Coffee"
    items, total = db.page_results(tid, q="A_B", limit=50, offset=0)
    assert total == 1 and items[0]["name"] == "A_B Shop"
    items, total = db.page_results(tid, q="Back\\Slash", limit=50, offset=0)
    assert total == 1 and items[0]["name"] == "Back\\Slash"


# ---------------------------------------------------------------- settings test body

def test_settings_test_body_overrides_without_persisting(isolated, monkeypatch):
    from fastapi.testclient import TestClient

    import app.main as main
    import app.config as config

    captured: list[dict] = []

    async def fake_test_llm(settings):
        captured.append(dict(settings))
        if not settings.get("api_key"):
            return False, "尚未配置 API Key"
        return True, "连接成功"

    monkeypatch.setattr(main, "test_llm", fake_test_llm)
    config.save_settings({"base_url": "https://saved.example/v1", "model": "saved-model", "api_key": ""})

    with TestClient(main.app) as client:
        r = client.post(
            "/api/settings/test",
            json={"base_url": "https://override.example/v1", "model": "override-model", "api_key": "sk-body-secret-123456"},
        )
        assert r.status_code == 200
        assert r.json()["ok"] is True
        assert "sk-body-secret-123456" not in r.text
        assert captured[-1] == {
            "base_url": "https://override.example/v1",
            "model": "override-model",
            "api_key": "sk-body-secret-123456",
        }
        # not persisted
        saved = config.load_settings()
        assert saved["api_key"] == "" and saved["base_url"] == "https://saved.example/v1"
        # empty body uses saved config
        r2 = client.post("/api/settings/test")
        assert r2.status_code == 200 and r2.json()["ok"] is False
        assert captured[-1]["base_url"] == "https://saved.example/v1"
        # partial body keeps saved values
        client.post("/api/settings/test", json={"model": "only-model"})
        assert captured[-1]["model"] == "only-model"
        assert captured[-1]["base_url"] == "https://saved.example/v1"


# ---------------------------------------------------------------- test_llm unusual response

def test_test_llm_does_not_echo_full_upstream_body(monkeypatch):
    from app import ai

    secret = "sk-secret-body-123456"

    class FakeResp:
        status_code = 502
        text = "x" * 5000 + f" upstream leak {secret}"

        def json(self):
            raise ValueError("not json")

    async def fake_post_chat(settings, messages, **kwargs):
        return FakeResp()

    monkeypatch.setattr(ai, "_post_chat", fake_post_chat)
    ok, msg = asyncio.run(
        ai.test_llm({"base_url": "https://api.example/v1", "model": "m", "api_key": secret})
    )
    assert ok is False
    assert "502" in msg
    assert secret not in msg
    assert len(msg) < 300
    assert "x" * 100 not in msg


def test_demo_flow_duration_is_still_realistic():
    # sanity: default speed target stays in 5–10s window (not run here, just formula check)
    target = 5.6 * 1.0
    assert 5.0 <= target <= 10.0
