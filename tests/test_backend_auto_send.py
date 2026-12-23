"""离线契约测试：按行业定时自动发与指标 Grid。"""
from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from fastapi.testclient import TestClient

API = "/api/auto-send/rules"
ACCOUNTS = "/api/mail/accounts"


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


def account(**overrides) -> dict:
    data = {
        "id": "", "name": "销售邮箱", "email": "sales@example.com", "protocol": "smtp",
        "host": "smtp.example.com", "port": 587, "username": "sales@example.com",
        "password": "secret-123", "is_default": True,
    }
    data.update(overrides)
    return data


def seed_company(industry="牙科", *, demo=False, email="desk@atlasdental.test",
                 name="Atlas Dental", opportunities=None) -> tuple[str, int]:
    from app import db

    task = db.create_task("AutoSend QA", "demo" if demo else "live", {}, 1, status="completed")
    assert db.insert_result(task["id"], {
        "place_key": f"as-{task['id']}", "name": name, "category": "Dental clinic",
        "industry": industry, "address": "1 Sydney", "emails": [email] if email else [],
        "website": "https://atlasdental.test", "is_demo": int(demo),
        "ai_opportunities": opportunities or ["预约提醒", "诊后回访", "咨询分流"],
        "positioning": "社区牙科诊所", "description": "提供牙齿护理及预约服务",
    })
    return task["id"], db.get_results(task["id"])[0]["id"]


def rule(**overrides) -> dict:
    data = {"industry": "牙科", "schedule_type": "interval", "interval_minutes": 30,
            "min_score": 60, "batch_size": 2, "account_id": ""}
    data.update(overrides)
    return data


def test_rule_crud_metrics_and_interval(client, monkeypatch):
    from app import auto_send, mail_accounts

    sent = []
    monkeypatch.setattr(mail_accounts, "send_message", lambda cfg, payload: sent.append((cfg["email"], payload["recipient"])))
    client.put(ACCOUNTS, json={"accounts": [account()]}).raise_for_status()
    task_id, result_id = seed_company()

    created = client.post(API, json=rule()).raise_for_status().json()
    assert created["status"] == "active"
    assert created["sent_count"] == 0 and created["avg_score"] is None
    assert created["pending_count"] == 1 and created["next_run_at"]
    assert created["account_email"] == "sales@example.com"

    # 重复行业与非法参数
    assert client.post(API, json=rule()).status_code == 400
    assert client.post(API, json=rule(industry="烘焙", interval_minutes=0)).status_code == 422
    assert client.post(API, json=rule(industry="烘焙", schedule_type="daily", run_time="25:00")).status_code == 400

    # 试跑不发送、不写指标
    preview = client.post(f"{API}/{created['id']}/run", json={"dry_run": True}).raise_for_status().json()
    assert preview["sent"] == 1 and len(sent) == 0
    assert client.get(API).json()["items"][0]["sent_count"] == 0

    # 真实自动发
    result = client.post(f"{API}/{created['id']}/run", json={"dry_run": False}).raise_for_status().json()
    assert result["sent"] == 1 and result["skipped"] == 0 and result["errors"] == 0
    assert sent == [("sales@example.com", "desk@atlasdental.test")]
    cell = result["rule"]
    assert cell["sent_count"] == 1 and cell["avg_score"] is not None and 60 <= cell["avg_score"] <= 100
    assert cell["last_sent_at"] and cell["last_run_at"] and cell["pending_count"] == 0
    assert cell["last_error"] == ""

    logs = client.get(f"{API}/{created['id']}/logs").raise_for_status().json()["items"]
    assert len(logs) == 1 and logs[0]["status"] == "sent" and logs[0]["result_id"] == result_id
    assert "自动批准并发送" in logs[0]["message"]

    # 已发送企业不会被重复发
    again = client.post(f"{API}/{created['id']}/run", json={"dry_run": False}).raise_for_status().json()
    assert again["sent"] == 0 and len(sent) == 1

    # 暂停 / 恢复 / 编辑定时
    paused = client.post(f"{API}/{created['id']}/pause").raise_for_status().json()
    assert paused["status"] == "paused" and paused["next_run_at"] is None
    resumed = client.post(f"{API}/{created['id']}/resume").raise_for_status().json()
    assert resumed["status"] == "active" and resumed["next_run_at"]
    edited = client.put(f"{API}/{created['id']}", json=rule(schedule_type="daily", run_time="08:30", interval_minutes=45)).raise_for_status().json()
    assert edited["schedule_type"] == "daily" and edited["run_time"] == "08:30"
    assert auto_send.parse_iso(edited["next_run_at"]) > auto_send.now_dt()

    assert client.delete(f"{API}/{created['id']}").raise_for_status().json()["ok"] is True
    assert client.get(API).json()["items"] == []
    assert client.get(f"{API}/{created['id']}/logs").status_code == 404


def test_due_scheduler_and_paused_rule(client, monkeypatch):
    from app import auto_send, db, mail_accounts

    sent = []
    monkeypatch.setattr(mail_accounts, "send_message", lambda cfg, payload: sent.append(payload["recipient"]))
    client.put(ACCOUNTS, json={"accounts": [account()]}).raise_for_status()
    seed_company(industry="牙科")
    seed_company(industry="咖啡店")

    active = client.post(API, json=rule(industry="牙科")).raise_for_status().json()
    paused = client.post(API, json=rule(industry="咖啡店", status="paused")).raise_for_status().json()
    with db._db() as conn:
        conn.execute("UPDATE auto_send_rules SET next_run_at=? WHERE id=?",
                     ((auto_send.now_dt() - timedelta(minutes=1)).isoformat(timespec="seconds"), active["id"]))
        conn.execute("UPDATE auto_send_rules SET next_run_at=? WHERE id=?",
                     ((auto_send.now_dt() - timedelta(minutes=1)).isoformat(timespec="seconds"), paused["id"]))
    due = auto_send.run_due_rules()
    assert len(due) == 1 and due[0]["industry"] == "牙科" and due[0]["sent"] == 1
    assert len(sent) == 1
    items = {c["industry"]: c for c in client.get(API).json()["items"]}
    assert items["牙科"]["sent_count"] == 1
    assert items["咖啡店"]["sent_count"] == 0
    assert auto_send.parse_iso(items["牙科"]["next_run_at"]) > auto_send.now_dt()


def test_demo_never_sent_and_low_score_skipped(client, monkeypatch):
    from app import mail_accounts

    def fail_send(*args, **kwargs):
        raise AssertionError("不应触发发送")

    monkeypatch.setattr(mail_accounts, "send_message", fail_send)
    client.put(ACCOUNTS, json={"accounts": [account()]}).raise_for_status()
    seed_company(industry="牙科", demo=True)
    demo_rule = client.post(API, json=rule()).raise_for_status().json()
    demo_run = client.post(f"{API}/{demo_rule['id']}/run", json={"dry_run": False}).raise_for_status().json()
    assert demo_run["sent"] == 0 and demo_run["rule"]["sent_count"] == 0
    assert client.get(f"{API}/{demo_rule['id']}/logs").json()["items"] == []

    # 真实企业但预评低于门槛 -> 跳过，不发送
    task_id, result_id = seed_company(industry="烘焙", name="Low Score Bakery")
    url = f"/api/tasks/{task_id}/mail"
    draft = client.post(url, json={"result_ids": [result_id]}).raise_for_status().json()["items"][0]
    edited = client.post(f"{url}/{result_id}", json={
        "action": "edit", "version": draft["version"],
        **{k: draft[k] for k in ("recipient", "subject", "body", "solution", "pitch")},
        "example": "模拟",
    }).raise_for_status().json()
    assert edited["score"] < 90
    bakery = client.post(API, json=rule(industry="烘焙", min_score=90)).raise_for_status().json()
    skipped = client.post(f"{API}/{bakery['id']}/run", json={"dry_run": False}).raise_for_status().json()
    assert skipped["sent"] == 0 and skipped["skipped"] == 1
    logs = client.get(f"{API}/{bakery['id']}/logs").json()["items"]
    assert logs[0]["status"] == "skipped"


def test_no_account_records_error_without_sending(client, monkeypatch):
    from app import mail_accounts

    def fail_send(*args, **kwargs):
        raise AssertionError("未配置账号不应触发发送")

    monkeypatch.setattr(mail_accounts, "send_message", fail_send)
    seed_company()
    created = client.post(API, json=rule()).raise_for_status().json()
    result = client.post(f"{API}/{created['id']}/run", json={"dry_run": False}).raise_for_status().json()
    assert result["sent"] == 0 and result["errors"] == 1
    assert "发件邮箱" in result["rule"]["last_error"]
    assert client.get(f"{API}/{created['id']}/logs").json()["items"][0]["status"] == "error"


def test_auto_sent_mail_version_and_feedback(client, monkeypatch):
    from app import db, mail_accounts

    monkeypatch.setattr(mail_accounts, "send_message", lambda cfg, payload: None)
    client.put(ACCOUNTS, json={"accounts": [account()]}).raise_for_status()
    task_id, result_id = seed_company()
    created = client.post(API, json=rule()).raise_for_status().json()
    client.post(f"{API}/{created['id']}/run", json={"dry_run": False}).raise_for_status()
    with db._db() as conn:
        row = conn.execute("SELECT payload, version FROM mail_versions WHERE result_id=? AND current=1",
                           (result_id,)).fetchone()
    import json
    payload = json.loads(row["payload"])
    assert payload["status"] == "approved" and payload["feedback"] == "sent"
    assert payload["sent_from"] == "sales@example.com" and payload["sent_at"]
    assert payload["auto_sent"] is True and payload["auto_approved"] is True
    assert row["version"] >= 3
