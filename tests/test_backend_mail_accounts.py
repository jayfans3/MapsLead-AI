"""后端：发件邮箱账号配置与 SMTP 发送的离线契约测试。"""
from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from fastapi.testclient import TestClient

ACCOUNTS = "/api/mail/accounts"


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


def account(**overrides) -> dict:
    data = {
        "id": "",
        "name": "销售邮箱",
        "email": "sales@example.com",
        "protocol": "smtp",
        "host": "smtp.example.com",
        "port": 587,
        "username": "sales@example.com",
        "password": "secret-123",
        "is_default": True,
    }
    data.update(overrides)
    return data


def seed_task(client, *, demo=False) -> tuple[str, int]:
    from app import db

    task = db.create_task("MA", "demo" if demo else "live", {}, 1, status="completed")
    result = db.insert_result(task["id"], {
        "place_key": "ma-1", "name": "Atlas Dental", "category": "Dental clinic",
        "industry": "牙科", "address": "1 Sydney", "emails": ["desk@atlasdental.test"],
        "is_demo": int(demo), "ai_opportunities": ["预约提醒"],
    })
    assert result
    rows = db.get_results(task["id"])
    return task["id"], rows[0]["id"]


# ------------------------------------------------------------------ 账号配置

def test_account_is_saved_and_password_is_masked(client):
    response = client.put(ACCOUNTS, json={"accounts": [account()]}).raise_for_status().json()
    items = response["items"]
    assert len(items) == 1
    item = items[0]
    assert item["email"] == "sales@example.com"
    assert item["protocol"] == "smtp"
    assert item["has_password"] is True
    assert item["password_masked"]
    assert "password" not in item
    # 明文密码只落在本机文件里
    saved = client.get(ACCOUNTS).raise_for_status().json()["items"]
    assert saved[0]["id"] == item["id"]


def test_invalid_account_is_rejected(client):
    response = client.put(ACCOUNTS, json={"accounts": [account(email="not-an-email")]})
    assert response.status_code == 400
    assert client.get(ACCOUNTS).json()["items"] == []


def test_password_is_kept_when_omitted(client):
    saved = client.put(ACCOUNTS, json={"accounts": [account()]}).raise_for_status().json()["items"][0]
    updated = client.put(ACCOUNTS, json={"accounts": [
        account(id=saved["id"], name="改名", password="")]}).raise_for_status().json()["items"][0]
    assert updated["name"] == "改名"
    assert updated["has_password"] is True


def test_default_account_is_unique(client):
    first = client.put(ACCOUNTS, json={"accounts": [account(email="a@example.com")]}).json()["items"][0]
    second = client.put(ACCOUNTS, json={"accounts": [account(email="b@example.com")]}).json()["items"][0]
    items = client.get(ACCOUNTS).json()["items"]
    assert len([i for i in items if i["is_default"]]) == 1


def test_account_test_endpoint_uses_stored_password(client, monkeypatch):
    from app import mail_accounts

    saved = client.put(ACCOUNTS, json={"accounts": [account()]}).raise_for_status().json()["items"][0]
    seen = {}

    def fake_test(cfg):
        seen.update(cfg)
        return True, "连接成功"

    monkeypatch.setattr(mail_accounts, "test_connection", fake_test)
    response = client.post(f"{ACCOUNTS}/test", json={"account": {
        "id": saved["id"], "name": "销售邮箱", "email": "sales@example.com", "protocol": "smtp",
        "host": "smtp.example.com", "port": 587, "username": "sales@example.com",
        "password": "", "is_default": True}})
    assert response.status_code == 200
    assert response.json()["ok"] is True
    assert seen["password"] == "secret-123"


# ------------------------------------------------------------------ 发送

def prepare_mail(client, task_id: str, result_id: int) -> dict:
    url = f"/api/tasks/{task_id}/mail"
    mail = client.post(url, json={"result_ids": [result_id]}).raise_for_status().json()["items"][0]
    mail = client.post(f"{url}/{result_id}", json={"version": mail["version"], "action": "approve"}).json()
    return mail


def test_approved_mail_can_be_sent(client, monkeypatch):
    from app import mail_accounts

    saved = client.put(ACCOUNTS, json={"accounts": [account()]}).raise_for_status().json()["items"][0]
    task_id, result_id = seed_task(client)
    mail = prepare_mail(client, task_id, result_id)

    sent = {}

    def fake_send(cfg, payload):
        sent["from"] = cfg["email"]
        sent["to"] = payload["recipient"]
        sent["subject"] = payload["subject"]

    monkeypatch.setattr(mail_accounts, "send_message", fake_send)
    response = client.post(f"/api/tasks/{task_id}/mail/{result_id}/send",
                           json={"version": mail["version"], "account_id": saved["id"]})
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["version"] == mail["version"] + 1
    assert result["sent_from"] == "sales@example.com"
    assert result["feedback"] == "sent"
    assert sent["to"] == "desk@atlasdental.test"
    assert sent["from"] == "sales@example.com"


def test_demo_mail_is_never_sent(client, monkeypatch):
    from app import mail_accounts

    saved = client.put(ACCOUNTS, json={"accounts": [account()]}).raise_for_status().json()["items"][0]
    task_id, result_id = seed_task(client, demo=True)
    mail = prepare_mail(client, task_id, result_id)

    def fail_send(*args, **kwargs):
        raise AssertionError("演示数据不应触发发送")

    monkeypatch.setattr(mail_accounts, "send_message", fail_send)
    response = client.post(f"/api/tasks/{task_id}/mail/{result_id}/send",
                           json={"version": mail["version"], "account_id": saved["id"]})
    assert response.status_code == 400
    assert "演示" in response.json()["detail"]


def test_unapproved_and_stale_mail_cannot_be_sent(client, monkeypatch):
    from app import mail_accounts

    saved = client.put(ACCOUNTS, json={"accounts": [account()]}).raise_for_status().json()["items"][0]
    task_id, result_id = seed_task(client)
    url = f"/api/tasks/{task_id}/mail"
    draft = client.post(url, json={"result_ids": [result_id]}).raise_for_status().json()["items"][0]

    monkeypatch.setattr(mail_accounts, "send_message", lambda *a, **k: None)
    unapproved = client.post(f"{url}/{result_id}/send",
                             json={"version": draft["version"], "account_id": saved["id"]})
    assert unapproved.status_code == 400

    mail = client.post(f"{url}/{result_id}", json={"version": draft["version"], "action": "approve"}).json()
    stale = client.post(f"{url}/{result_id}/send",
                        json={"version": draft["version"], "account_id": saved["id"]})
    assert stale.status_code == 409


def test_unknown_account_is_rejected(client):
    task_id, result_id = seed_task(client)
    mail = prepare_mail(client, task_id, result_id)
    response = client.post(f"/api/tasks/{task_id}/mail/{result_id}/send",
                           json={"version": mail["version"], "account_id": "missing"})
    assert response.status_code == 404


# ------------------------------------------------------------------ 发送日志

def test_successful_send_writes_task_logs(client, monkeypatch):
    from app import db, mail_accounts

    saved = client.put(ACCOUNTS, json={"accounts": [account()]}).raise_for_status().json()["items"][0]
    task_id, result_id = seed_task(client)
    mail = prepare_mail(client, task_id, result_id)

    def fake_send(cfg, payload, transcript=None):
        assert transcript is not None
        transcript.write("send: 'AUTH PLAIN ***'\n")
        transcript.write("reply: b'235 ok'\n")

    monkeypatch.setattr(mail_accounts, "send_message", fake_send)
    response = client.post(f"/api/tasks/{task_id}/mail/{result_id}/send",
                           json={"version": mail["version"], "account_id": saved["id"]})
    assert response.status_code == 200, response.text
    logs = db.get_logs(task_id, limit=50)
    text = "\n".join(item["message"] for item in logs)
    assert "发送邮件" in text and "发送成功" in text
    assert "SMTP 会话" in text and "235 ok" in text


def test_failed_send_returns_smtp_session_and_logs_it(client, monkeypatch):
    from app import db, mail_accounts

    saved = client.put(ACCOUNTS, json={"accounts": [account()]}).raise_for_status().json()["items"][0]
    task_id, result_id = seed_task(client)
    mail = prepare_mail(client, task_id, result_id)

    def fake_send(cfg, payload, transcript=None):
        transcript.write("reply: b'535 5.7.8 Username and Password not accepted'\n")
        raise mail_accounts.MailSendError("认证失败：授权码无效")

    monkeypatch.setattr(mail_accounts, "send_message", fake_send)
    response = client.post(f"/api/tasks/{task_id}/mail/{result_id}/send",
                           json={"version": mail["version"], "account_id": saved["id"]})
    assert response.status_code == 502
    detail = response.json()["detail"]
    assert "授权码无效" in detail
    assert "SMTP 会话" in detail and "Username and Password not accepted" in detail
    logs = db.get_logs(task_id, limit=50)
    text = "\n".join(item["message"] for item in logs)
    assert "发送失败" in text and "SMTP 会话" in text


def test_account_test_reports_diagnosis_and_advice(client, monkeypatch):
    from app import mail_accounts

    def fake_test(cfg, transcript=None):
        return False, "无法连接 SMTP 服务器：连接被拒绝"

    def fake_diagnose(cfg):
        return {
            "host": cfg["host"],
            "current": {"protocol": cfg["protocol"], "port": cfg["port"]},
            "results": [{"protocol": "smtps", "port": 465, "ok": True, "message": "握手正常"}],
            "advice": {"protocol": "smtps", "port": 465, "label": "SMTPS · SSL/TLS · 465"},
        }

    monkeypatch.setattr(mail_accounts, "test_connection", fake_test)
    monkeypatch.setattr(mail_accounts, "diagnose_account", fake_diagnose)
    response = client.post(f"{ACCOUNTS}/test", json={"account": account()})
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["ok"] is False
    assert data["advice"]["port"] == 465
    assert data["diagnosis"]["results"][0]["ok"] is True
    assert "建议改用" in data["message"]


# ------------------------------------------------------------------ 发送期间不占用数据库写锁

def test_send_does_not_hold_write_lock_during_smtp(client, monkeypatch):
    import sqlite3
    from app import db, mail_accounts

    saved = client.put(ACCOUNTS, json={"accounts": [account()]}).raise_for_status().json()["items"][0]
    task_id, result_id = seed_task(client)
    mail = prepare_mail(client, task_id, result_id)
    seen = {}

    def fake_send(cfg, payload):
        conn = sqlite3.connect(db.DB_PATH, timeout=0.3)
        try:
            conn.execute("INSERT INTO logs(task_id, ts, level, message) VALUES (?, ?, ?, ?)",
                         ("concurrent-writer", db.now_iso(), "info", "发送期间写入"))
            conn.commit()
            seen["ok"] = True
        except sqlite3.OperationalError as error:
            seen["error"] = str(error)
        finally:
            conn.close()

    monkeypatch.setattr(mail_accounts, "send_message", fake_send)
    response = client.post(f"/api/tasks/{task_id}/mail/{result_id}/send",
                           json={"version": mail["version"], "account_id": saved["id"]})
    assert response.status_code == 200, response.text
    assert seen.get("ok") is True, seen


def test_mail_cannot_be_edited_while_sending(client, monkeypatch):
    import threading
    from fastapi import HTTPException
    from app import mail_accounts, mail as mail_module

    saved = client.put(ACCOUNTS, json={"accounts": [account()]}).raise_for_status().json()["items"][0]
    task_id, result_id = seed_task(client)
    mail = prepare_mail(client, task_id, result_id)
    started, release = threading.Event(), threading.Event()

    def blocking_send(cfg, payload):
        started.set()
        assert release.wait(5)

    monkeypatch.setattr(mail_accounts, "send_message", blocking_send)
    outcome = {}

    def run_send():
        try:
            outcome["mail"] = mail_module.deliver_mail(
                task_id, result_id, {"email": "sales@example.com"}, version=mail["version"])
        except Exception as error:  # noqa: BLE001
            outcome["error"] = error

    worker = threading.Thread(target=run_send)
    worker.start()
    try:
        assert started.wait(5)
        with pytest.raises(HTTPException) as excinfo:
            mail_module.change_mail(task_id, result_id,
                                    mail_module.Review(version=mail["version"], action="approve"))
        assert excinfo.value.status_code == 409
        assert "正在发送" in excinfo.value.detail
    finally:
        release.set()
        worker.join(timeout=5)
    assert "error" not in outcome, outcome.get("error")
    assert outcome["mail"]["sent_from"] == "sales@example.com"
