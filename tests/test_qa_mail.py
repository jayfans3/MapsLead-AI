"""Offline contract tests for the manual mail review workflow."""
import socket
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from fastapi.testclient import TestClient


LIMITS = dict(匹配度=25, 可实施性=20, 商业价值=20, 案例=15, 话术=10, 邀约=10)
EDITABLE = ("recipient", "subject", "body", "solution", "pitch", "example")
LIBRARY = "/api/mail/library"


@pytest.fixture
def client(monkeypatch):
    def offline(*args, **kwargs):
        pytest.fail("Mail workflow attempted network access")

    monkeypatch.setattr(socket, "getaddrinfo", offline)
    connect = socket.socket.connect

    def local_only(sock, address):
        # Windows asyncio creates its wakeup socketpair over loopback.
        if address[0] not in ("127.0.0.1", "::1"):
            offline()
        return connect(sock, address)

    monkeypatch.setattr(socket.socket, "connect", local_only)
    monkeypatch.setattr(socket.socket, "connect_ex", offline)
    monkeypatch.setenv("LLM_BASE_URL", "https://offline.invalid/v1")
    monkeypatch.setenv("LLM_API_KEY", "")
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(key, "")
        monkeypatch.setenv(key.lower(), "")

    with TemporaryDirectory() as folder:
        monkeypatch.setenv("MAPS_DATA_DIR", folder)
        from app import config, db

        # Other suites may already have imported these module-level paths.
        for module in (config, db):
            monkeypatch.setattr(module, "DATA_DIR", Path(folder))
            monkeypatch.setattr(module, "DB_PATH", Path(folder) / "app.db")
        monkeypatch.setattr(config, "SETTINGS_PATH", Path(folder) / "settings.json")
        from app.main import app

        with TestClient(app) as api:
            yield api


def seed(count=1, *, demo=False, missing=False):
    from app import db

    task = db.create_task("QA", "demo" if demo else "live", {}, 1, status="completed")
    for i in range(count):
        assert db.insert_result(task["id"], {
            "place_key": f"qa-{i}", "name": f"Atlas Dental {i}",
            "category": "Dental clinic", "industry": "牙科", "address": f"{i} Sydney",
            "rating": 4.7 if i % 2 else 3.2, "reviews": 120,
            "emails": [] if missing and i == 0 else [f"desk{i}@atlasdental.test"],
            "website": "https://atlasdental.test", "is_demo": int(demo),
            "ai_opportunities": ["预约提醒", "诊后回访", "咨询分流"],
            "positioning": "社区牙科诊所", "description": "提供牙齿护理及预约服务",
        })
    return f"/api/tasks/{task['id']}/mail", sorted(r["id"] for r in db.get_results(task["id"]))


def items(client, url=LIBRARY):
    return client.get(url).raise_for_status().json()["items"]


def generate(client, url, ids):
    result = client.post(url, json={"result_ids": ids}).raise_for_status().json()["items"]
    assert sorted(m["result_id"] for m in result) == sorted(ids)
    return result


def check_score(mail):
    scores = mail["scores"]
    assert scores.keys() == LIMITS.keys()
    for key, cap in LIMITS.items():
        assert type(scores[key]) is int and 0 <= scores[key] <= cap
    assert type(mail["score"]) is int and mail["score"] == sum(scores.values())
    assert isinstance(mail["suggestions"], list)
    assert all(isinstance(s, str) and s.strip() for s in mail["suggestions"])


def post(client, url, mail, action, **fields):
    if action == "edit":
        fields = {**{k: mail[k] for k in EDITABLE}, **fields}
    return client.post(f"{url}/{mail['result_id']}", json={
        "action": action, "version": mail["version"], **fields,
    })


def change(client, url, mail, action, **fields):
    updated = post(client, url, mail, action, **fields).raise_for_status().json()
    assert updated["result_id"] == mail["result_id"]
    assert updated["version"] == mail["version"] + 1
    check_score(updated)
    return updated


def test_all_candidates_and_selected_batch(client):
    url, ids = seed(52, missing=True)
    rows = {c["id"]: c for c in items(client, url)}
    assert sorted(rows) == ids
    assert rows[ids[0]]["emails"] == []
    assert all(c["mail"] is None and not c["is_demo"] and c["reviews"] == 120
               and c["ai_opportunities"] for c in rows.values())
    selected = [rid for rid, c in rows.items() if c["emails"] and c["rating"] >= 4
                and "Sydney" in c["address"] and "Atlas" in c["name"] and c["industry"] == "牙科"]
    assert sorted(selected) == ids[1::2]
    for invalid in ([], ids[1:]):
        assert client.post(url, json={"result_ids": invalid}).status_code in (400, 422)
    batch = generate(client, url, selected)
    for m in batch:
        check_score(m)
        assert m["status"] == "draft" and m["feedback"] == "none"
        assert m["recipient"] in rows[m["result_id"]]["emails"]
        assert all(m[k].strip() for k in EDITABLE)
        assert "模拟" in m["example"]
    expected = {m["result_id"]: m for m in batch}
    assert all(c["mail"] == expected.get(c["id"]) for c in items(client, url))
    assert items(client) == []


def test_batch_upper_bound(client):
    url, ids = seed(50)
    assert len(generate(client, url, ids)) == 50


def test_optimistic_lock_and_idempotence(client):
    url, ids = seed()
    draft, = generate(client, url, ids)
    assert post(client, url, draft, "feedback", feedback="sent", note="").status_code in (400, 409, 422)
    edited = change(client, url, draft, "edit", subject="QA review 813")
    assert edited["subject"] == "QA review 813"
    assert generate(client, url, ids) == [edited]
    approved = change(client, url, edited, "approve")
    assert approved["status"] == "approved" and approved["feedback"] == "none"
    assert generate(client, url, ids) == [approved]
    sent = change(client, url, approved, "feedback", feedback="sent", note="Manual")
    assert sent["feedback"] == "sent" and sent["note"] == "Manual"
    for action, fields in (("edit", {"subject": "stale"}), ("approve", {}),
                           ("optimize", {}), ("feedback", {"feedback": "negative", "note": ""})):
        assert post(client, url, approved, action, **fields).status_code == 409
    assert generate(client, url, ids) == [sent]
    assert items(client, url)[0]["mail"] == sent


@pytest.mark.parametrize("action", ["edit", "optimize"])
def test_revision_resets_approval_preserves_positive_history(client, action):
    url, ids = seed()
    draft, = generate(client, url, ids)
    short = change(client, url, draft, "edit", body="Hello Atlas, QA-813.", example="模拟示例")
    assert short["score"] < draft["score"]
    approved = change(client, url, short, "approve")
    reply = change(client, url, approved, "feedback", feedback="positive", note="QA reply")
    revised = change(client, url, reply, action, **({"subject": "Revision"} if action == "edit" else {}))
    assert revised["status"] == "draft" and revised["feedback"] == "none" and not revised["note"]
    assert "QA-813" in revised["body"]
    if action == "optimize":
        assert revised["score"] > short["score"]
    history, = items(client)
    assert history["name"] == "Atlas Dental 0" and history["industry"] == "牙科"
    for key in ("result_id", "version", "subject", "body", "note", "feedback"):
        assert history[key] == reply[key]


def test_library_threshold_feedback_priority_and_negative_advice(client):
    url, ids = seed(3)
    first, second, third = generate(client, url, ids)
    high = change(client, url, first, "approve")
    if high["score"] < 85:
        high = change(client, url, change(client, url, high, "optimize"), "approve")
    assert high["score"] >= 85
    low = change(client, url, second, "edit", body="Hello.", pitch="介绍", solution="方案", example="模拟")
    assert low["score"] < 85
    low = change(client, url, low, "approve")
    assert [m["result_id"] for m in items(client)] == [high["result_id"]]
    meeting = change(client, url, low, "feedback", feedback="meeting", note="Booked")
    assert [m["result_id"] for m in items(client)] == [meeting["result_id"], high["result_id"]]
    negative = change(client, url, change(client, url, third, "approve"), "feedback",
                      feedback="negative", note="Not relevant")
    assert negative["feedback"] == "negative" and negative["suggestions"]


def test_demo_excluded_even_if_approved(client):
    url, ids = seed(demo=True)
    assert items(client, url)[0]["is_demo"]
    draft, = generate(client, url, ids)
    approved = change(client, url, draft, "approve")
    assert approved["status"] == "approved"
    assert items(client) == []
    response = post(client, url, approved, "feedback", feedback="positive", note="Demo")
    assert response.status_code in (200, 400, 403, 409, 422)
    assert items(client) == []


def test_cross_task_rejection_and_cascade(client):
    from app import db

    url, ids = seed()
    other, more = seed()
    assert client.post(url, json={"result_ids": ids + more}).status_code in (400, 403, 404, 422)
    assert items(client, other)[0]["mail"] is None
    for path, selected in ((url, ids), (other, more)):
        mail, = generate(client, path, selected)
        approved = change(client, path, mail, "approve")
        change(client, path, approved, "feedback", feedback="positive", note="Interested")
    foreign = items(client, other)[0]["mail"]
    assert post(client, url, foreign, "edit", subject="Wrong task").status_code in (400, 403, 404, 422)
    assert sorted(m["result_id"] for m in items(client)) == ids + more
    client.delete(url.removesuffix("/mail")).raise_for_status()
    assert client.get(url).status_code == 404
    assert [m["result_id"] for m in items(client)] == more
    assert items(client, other)[0]["mail"] == foreign
    with db._db() as conn:
        assert not conn.execute("SELECT 1 FROM mail_versions WHERE result_id=?", ids).fetchone()


@pytest.mark.parametrize("recipient", ["", "not-an-email", "a@b.test,c@d.test",
                                      "a@b.test\r\nBcc: c@d.test"])
def test_invalid_recipient_never_approved(client, recipient):
    url, ids = seed()
    draft, = generate(client, url, ids)
    response = post(client, url, draft, "edit", recipient=recipient)
    if response.is_success:
        response = post(client, url, response.json(), "approve")
    assert response.status_code in (400, 422)
    assert items(client, url)[0]["mail"]["status"] == "draft"
    assert not items(client)
