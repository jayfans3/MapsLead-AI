"""后端：邮件任务候选列表的分页与服务端筛选契约。

列表不再整包返回：带 limit 时只回一页并给出命中总数；筛选条件在服务端执行。
"""
from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from fastapi.testclient import TestClient

TOTAL = 250


@pytest.fixture
def client(monkeypatch):
    with TemporaryDirectory() as folder:
        monkeypatch.setenv("MAPS_DATA_DIR", folder)
        from app import config, db

        for module in (config, db):
            monkeypatch.setattr(module, "DATA_DIR", Path(folder))
            monkeypatch.setattr(module, "DB_PATH", Path(folder) / "app.db")
        monkeypatch.setattr(config, "SETTINGS_PATH", Path(folder) / "settings.json")
        monkeypatch.setattr(config, "MAIL_ACCOUNTS_PATH", Path(folder) / "mail_accounts.json")
        from app.main import app

        with TestClient(app) as api:
            yield api


@pytest.fixture
def task_id(client):
    from app import db

    task = db.create_task("roofing contractor 等 22 个搜索词", "live", {}, 22, status="completed")
    for i in range(TOTAL):
        db.insert_result(task["id"], {
            "place_key": f"place-{i}",
            "name": f"Roofing Co {i}",
            "category": "Roofing contractor",
            "industry": "Roofing" if i % 2 else "Gutter",
            "address": f"{i} Main St",
            "emails": [f"desk{i}@roof.test"] if i % 3 else [],
            "rating": 3.0 + (i % 20) / 10,
            "reviews": i,
            "ai_opportunities": ["风暴损伤评估"],
            "is_demo": 0,
        })
    return task["id"]


def url(task_id: str) -> str:
    return f"/api/tasks/{task_id}/mail"


def test_default_call_still_returns_everything(client, task_id):
    """不传 limit 时保持旧行为，老调用方不受影响。"""
    data = client.get(url(task_id)).json()
    assert len(data["items"]) == TOTAL
    assert data["total"] == TOTAL
    assert data["all"] == TOTAL


def test_limit_returns_one_page_with_total(client, task_id):
    data = client.get(url(task_id), params={"limit": 100}).json()
    assert len(data["items"]) == 100
    assert data["total"] == TOTAL
    assert data["all"] == TOTAL
    assert data["offset"] == 0


def test_second_page_does_not_overlap_first(client, task_id):
    first = client.get(url(task_id), params={"limit": 100}).json()["items"]
    second = client.get(url(task_id), params={"limit": 100, "offset": 100}).json()["items"]
    assert len(second) == 100
    assert not {c["id"] for c in first} & {c["id"] for c in second}
    assert first[0]["id"] < second[0]["id"]


def test_last_page_is_partial(client, task_id):
    data = client.get(url(task_id), params={"limit": 100, "offset": 200}).json()
    assert len(data["items"]) == TOTAL - 200


def test_search_filters_on_server(client, task_id):
    data = client.get(url(task_id), params={"limit": 100, "q": "Roofing Co 17"}).json()
    assert data["total"] == 11  # Roofing Co 17 与 Roofing Co 170-179
    assert all("roofing co 17" in c["name"].lower() for c in data["items"])
    assert data["all"] == TOTAL


def test_email_and_rating_filters(client, task_id):
    with_email = client.get(url(task_id), params={"limit": 500, "email": "yes"}).json()
    without = client.get(url(task_id), params={"limit": 500, "email": "no"}).json()
    assert with_email["total"] + without["total"] == TOTAL
    assert all(c["emails"] for c in with_email["items"])
    assert all(not c["emails"] for c in without["items"])
    rated = client.get(url(task_id), params={"limit": 500, "rating": "4.5"}).json()
    assert all(c["rating"] >= 4.5 for c in rated["items"])
    assert rated["total"] < TOTAL


def test_status_filter_uses_current_mail_version(client, task_id):
    from app import db

    rows = db.get_results(task_id)
    assert rows
    with db._db() as conn:
        conn.execute(
            """INSERT INTO mail_versions(result_id, version, current, payload)
               VALUES (?, 1, 1, ?)""",
            (rows[0]["id"], '{"status":"draft","version":1,"score":60,"scores":{},"suggestions":[]}'),
        )
    data = client.get(url(task_id), params={"limit": 500, "status": "draft"}).json()
    assert data["total"] == 1
    assert data["items"][0]["mail"]["status"] == "draft"


def test_bad_paging_argument_is_rejected(client, task_id):
    # limit 是 int 参数，FastAPI 先挡（422）；rating 是字符串，落业务校验（400）。
    assert client.get(url(task_id), params={"limit": "abc"}).status_code == 422
    assert client.get(url(task_id), params={"rating": "abc"}).status_code == 400
    assert client.get(url(task_id), params={"limit": -5, "offset": -1}).status_code == 200


def test_single_candidate_endpoint(client, task_id):
    from app import db

    rows = db.get_results(task_id)
    result_id = rows[3]["id"]
    item = client.get(f"{url(task_id)}/{result_id}").json()
    assert item["id"] == result_id
    assert item["name"] == "Roofing Co 3"
    assert client.get(f"{url(task_id)}/999999").status_code == 404
