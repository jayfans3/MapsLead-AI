"""Offline outreach contract: real task worker, SQLite and ASGI, synthetic inputs."""
import json
import re
import socket
import time
from collections import Counter
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient


META = {"website_title": "North Dental", "audit": {"pages": ["/", "/contact"]}}
DRAFT = {
    "solution": "用 AI 归类诊所预约请求，由前台确认空档。",
    "pitch": "您好，能否演示如何减少前台重复确认预约的时间？",
    "subject": "A booking assistant for North Dental",
    "body": "Hi North Dental,\n\nAI can sort booking requests for staff review. "
            "Would you be open to a short demo next week?",
}


@pytest.mark.parametrize("body", [
    "您好，我们的 AI 可以整理预约请求，您有时间看演示吗？",
    "An AI assistant could summarize booking requests for your staff to review.",
    "Hello North Dental, would you be open to a short demo next week?",
])
def test_incomplete_english_draft_uses_local_template(body):
    from app.ai import outreach_for

    place = {"name": "North Dental", "category": "Dental clinic"}
    draft = {**DRAFT, "source": "AI 大模型", "body": body}
    assert outreach_for(place, draft) == outreach_for(place, None)


class SyntheticMaps:
    def __init__(self, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def search_briefs(self, query, max_results):
        return [{"place_key": "north", "name": "North Dental"}]

    async def fetch_place(self, brief, query):
        return {**brief, "category": "Dentist", "source_query": query, "extra": META.copy()}


@pytest.fixture
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected network access")

    with TemporaryDirectory() as directory:
        monkeypatch.setenv("MAPS_DATA_DIR", directory)
        monkeypatch.setenv("MAPS_DEMO_SPEED", "0")
        monkeypatch.setattr(socket, "getaddrinfo", forbidden)
        connect = socket.socket.connect

        def local_only(sock, address):
            # Windows asyncio creates a loopback socket pair for its wakeup pipe.
            if isinstance(address, tuple) and address[0] in ("127.0.0.1", "::1"):
                return connect(sock, address)
            forbidden()

        monkeypatch.setattr(socket.socket, "connect", local_only)
        from app import ai, config, db, main, manager

        # Other test modules may have imported these paths before this fixture.
        root = Path(directory)
        for module in (config, db):
            monkeypatch.setattr(module, "DATA_DIR", root)
            monkeypatch.setattr(module, "DB_PATH", root / "app.db")
        monkeypatch.setattr(config, "SETTINGS_PATH", root / "settings.json")
        monkeypatch.setattr(main, "_probe_google", lambda *a, **kw: False)
        monkeypatch.setattr(main, "_probe_google_proxy", lambda *a, **kw: False)
        monkeypatch.setattr(manager.TaskManager, "_load_scraper_maps",
                            lambda self: (SyntheticMaps, RuntimeError, ValueError))
        settings = {"model": "qa", "base_url": "https://qa.invalid/v1", "api_key": "fake"}
        monkeypatch.setattr(manager, "load_settings", lambda: settings.copy())
        chat = AsyncMock(side_effect=forbidden)
        monkeypatch.setattr(ai, "_post_chat", chat)
        with TestClient(main.app) as client:
            yield client, db, chat


def run_task(client, **payload):
    response = client.post("/api/tasks", json=payload)
    assert response.status_code == 201
    task_id = response.json()["id"]
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        task = client.get(f"/api/tasks/{task_id}").raise_for_status().json()
        if task["status"] not in ("queued", "running"):
            assert task["status"] == "completed", task["error"]
            return task_id
        time.sleep(0.05)
    pytest.fail("Offline worker timed out")


def results(client, task_id):
    page = client.get(f"/api/tasks/{task_id}/results").raise_for_status().json()
    assert len(page["items"]) == page["total"]
    return page["items"]


def check_draft(row, source="本地规则"):
    draft = row["extra"]["outreach"]
    for key in (*DRAFT, "source"):
        assert isinstance(draft[key], str) and draft[key].strip(), key
    assert draft["source"] == source
    for key in ("solution", "pitch"):
        assert re.search(r"[\u4e00-\u9fff]", draft[key])
    for key in ("subject", "body"):
        assert re.search("[a-zA-Z]+", draft[key])
        assert not re.search(r"[\u4e00-\u9fff]", draft[key])
    return draft


def test_demo_three_industries(offline):
    client, _, chat = offline
    rows = results(client, run_task(client, demo=True))
    assert sorted(Counter(r["source_query"] for r in rows).values()) == [4, 4, 4]
    solutions = set()
    for row in rows:
        draft = check_draft(row)
        solutions.add(draft["solution"].replace(row["name"], ""))
        assert re.search(r"\bAI\b", draft["body"], re.I)
        assert re.search(r"demo|call|meeting|chat|minutes?|walkthrough", draft["body"], re.I)
    assert len(solutions) >= 3
    chat.assert_not_awaited()


def test_legacy_missing_and_saved_draft(offline):
    client, db, chat = offline
    task_id = db.create_task("Legacy", "live", {}, 1, status="completed")["id"]
    saved = {**DRAFT, "source": "AI 大模型"}
    for key, extra in [("empty", {}), ("legacy", META), ("saved", {**META, "outreach": saved})]:
        assert db.insert_result(task_id, {"place_key": key, "name": "North Dental",
                                          "category": "Dentist", "extra": extra})
    rows = {row["place_key"]: row for row in results(client, task_id)}
    check_draft(rows["empty"])
    check_draft(rows["legacy"])
    for key in ("legacy", "saved"):
        for field, value in META.items():
            assert rows[key]["extra"][field] == value
    assert rows["saved"]["extra"]["outreach"] == saved
    chat.assert_not_awaited()


@pytest.mark.parametrize("case", ["generated", "missing", "incomplete", "unavailable"])
def test_live_one_model_call_and_fallback(offline, case):
    client, db, chat = offline
    answer = {"industry": "牙科", "description": "牙科诊所", "positioning": "社区口腔护理",
              "ai_opportunities": ["预约提醒", "复诊安排", "前台咨询"]}
    if case == "generated":
        answer["outreach"] = DRAFT
    elif case == "incomplete":
        answer["outreach"] = {**DRAFT, "body": "   "}
    chat.side_effect = None
    chat.return_value = httpx.Response(
        503 if case == "unavailable" else 200,
        json={"choices": [{"message": {"content": json.dumps(answer, ensure_ascii=False)}}]},
    )
    task_id = run_task(client, queries=["dentist"], enrich=False)
    [row] = results(client, task_id)
    chat.assert_awaited_once()
    for field, value in META.items():
        assert row["extra"][field] == value
    if case == "generated":
        draft = check_draft(row, "AI 大模型")
        for field, value in DRAFT.items():
            assert draft[field] == value
        assert db.get_results(task_id)[0]["extra"]["outreach"] == draft
    else:
        check_draft(row)
        if case in ("missing", "incomplete"):
            assert row["positioning"] == answer["positioning"]
