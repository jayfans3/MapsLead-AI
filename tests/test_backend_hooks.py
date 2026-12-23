"""离线契约测试：邮件意向钩子地址、公开回调与后台通知列表。"""
from __future__ import annotations

import base64
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from fastapi.testclient import TestClient

EVENTS = "/api/hooks/events"
SEEN = "/api/hooks/events/seen"
PUBLIC_BASE = "https://leads.example.test/app"


@pytest.fixture
def client(monkeypatch):
    with TemporaryDirectory() as folder:
        monkeypatch.setenv("MAPS_DATA_DIR", folder)
        monkeypatch.setenv("NO_PROXY", "*")
        monkeypatch.setenv("PUBLIC_BASE_URL", PUBLIC_BASE)
        from app import config, db

        for module in (config, db):
            monkeypatch.setattr(module, "DATA_DIR", Path(folder))
            monkeypatch.setattr(module, "DB_PATH", Path(folder) / "app.db")
        monkeypatch.setattr(config, "SETTINGS_PATH", Path(folder) / "settings.json")
        monkeypatch.setattr(config, "MAIL_ACCOUNTS_PATH", Path(folder) / "mail_accounts.json")
        from app.main import app

        with TestClient(app) as api:
            yield api


def seed_company(title="Hook QA", *, name="Atlas Dental", email="desk@atlasdental.test",
                 demo=False) -> tuple[str, int]:
    from app import db

    task = db.create_task(title, "demo" if demo else "live", {}, 1, status="completed")
    assert db.insert_result(task["id"], {
        "place_key": f"hook-{task['id']}", "name": name, "category": "Dental clinic",
        "industry": "牙科", "address": "1 Sydney", "emails": [email] if email else [],
        "website": "https://atlasdental.test", "is_demo": int(demo),
        "ai_opportunities": ["预约提醒", "诊后回访", "咨询分流"],
        "positioning": "社区牙科诊所", "description": "提供牙齿护理及预约服务",
    })
    return task["id"], db.get_results(task["id"])[0]["id"]


def generate_draft(client, task_id: str, result_id: int) -> dict:
    url = f"/api/tasks/{task_id}/mail"
    client.post(url, json={"result_ids": [result_id]}).raise_for_status()
    candidates = client.get(url).raise_for_status().json()["items"]
    return next(c for c in candidates if c["id"] == result_id)


def test_token_roundtrip_and_tamper_resistance(monkeypatch):
    from app import hooks

    token = hooks.make_token("ab12cd34", 42)
    encoded = token.split(".", 1)[0]
    decoded = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)).decode("utf-8")
    assert decoded == "ab12cd34:42"
    assert hooks.parse_token(token) == ("ab12cd34", 42)
    assert token == hooks.make_token("ab12cd34", 42)
    # 篡改签名、篡改载荷或格式不合法都必须拒绝
    last = token[-1]
    assert hooks.parse_token(token[:-1] + ("0" if last != "0" else "1")) is None
    forged = base64.urlsafe_b64encode(b"ab12cd34:43").decode().rstrip("=") + "." + token.split(".")[1]
    assert hooks.parse_token(forged) is None
    for bad in ("", "garbage", "abc.def", "YWJj", "YWI6MA.0000000000000000"):
        assert hooks.parse_token(bad) is None

    monkeypatch.setenv("PUBLIC_BASE_URL", "https://hooks.example.test/sub/")
    url = hooks.hook_url("ab12cd34", 42)
    assert url == f"https://hooks.example.test/sub/api/hook/{token}"
    monkeypatch.delenv("PUBLIC_BASE_URL", raising=False)
    assert hooks.hook_url("ab12cd34", 42) == f"http://127.0.0.1:8000/api/hook/{token}"


def test_draft_auto_inserts_hook_at_closing_and_is_idempotent(client):
    from app import hooks, mail_content

    task_id, result_id = seed_company()
    candidate = generate_draft(client, task_id, result_id)
    expected = hooks.hook_url(task_id, result_id)
    assert candidate["hook_url"] == expected
    assert hooks.parse_token(expected.rsplit("/", 1)[-1]) == (task_id, result_id)

    body = candidate["mail"]["body"]
    line = mail_content.hook_line(expected)
    assert body.count(expected) == 1
    assert body.rstrip().endswith(line)
    assert "售前" not in body  # 邮件正文保持对方语言，不混入中文页面文案

    # 已有祝福语/署名时插在它之前；重复调用不重复插入
    signed = "Hello,\n\nWould you be open to a 15-minute call?\n\nBest regards,\nAtlas Team"
    once = mail_content._with_hook(signed, expected)
    assert email_order(once, line) < email_order(once, "Best regards,")
    twice = mail_content._with_hook(once, expected)
    assert twice == once and twice.count(expected) == 1


def email_order(text: str, needle: str) -> int:
    return text.index(needle)


def test_optimize_reinserts_hook_before_closing(client):
    from app import hooks

    task_id, result_id = seed_company()
    url = f"/api/tasks/{task_id}/mail"
    draft = client.post(url, json={"result_ids": [result_id]}).raise_for_status().json()["items"][0]
    hook_url = hooks.hook_url(task_id, result_id)
    edited = client.post(f"{url}/{result_id}", json={
        "action": "edit", "version": draft["version"],
        **{k: draft[k] for k in ("recipient", "subject", "solution", "pitch", "example")},
        "body": "Hello Atlas Dental,\n\nWould you be open to a 15-minute demo?\n\nBest regards,\nAtlas Team",
    }).raise_for_status().json()
    assert hook_url not in edited["body"]
    optimized = client.post(f"{url}/{result_id}", json={
        "action": "optimize", "version": edited["version"],
    }).raise_for_status().json()
    assert optimized["body"].count(hook_url) == 1
    assert optimized["body"].index(mail_hook_line(hook_url)) < optimized["body"].index("Best regards,")


def mail_hook_line(hook_url: str) -> str:
    return f"If you'd like to talk, click here to let us know: {hook_url}"


def test_public_hook_records_intent_and_shows_presales_notice(client):
    from app import hooks

    task_id, result_id = seed_company(title="Hook 通知任务")
    candidate = generate_draft(client, task_id, result_id)
    hook_url = candidate["hook_url"]
    path = hook_url[len(PUBLIC_BASE):]

    response = client.get(path, headers={
        "User-Agent": "MailClient/1.0",
        "Referer": "https://mail.example.test/inbox",
        "X-Forwarded-For": "203.0.113.9, 10.0.0.1",
    })
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    assert "no-store" in response.headers.get("cache-control", "")
    assert "售前人员" in response.text and "尽快与您联系" in response.text
    assert "presales team contact you" in response.text

    data = client.get(EVENTS).raise_for_status().json()
    assert data["unseen"] == 1 and data["total"] == 1
    event = data["items"][0]
    assert event["task_id"] == task_id and event["task_title"] == "Hook 通知任务"
    assert event["task_exists"] is True
    assert event["result_id"] == result_id
    assert event["company"] == "Atlas Dental"
    assert event["recipient"] == "desk@atlasdental.test"
    assert event["subject"] == candidate["mail"]["subject"]
    assert event["ip"] == "203.0.113.9"
    assert event["user_agent"] == "MailClient/1.0"
    assert event["referer"] == "https://mail.example.test/inbox"
    assert event["seen"] is False

    # 再次点击会新增一条回调；无效 token 返回 404 页面且不落库
    assert client.get(path).status_code == 200
    bad = client.get("/api/hook/not-a-valid-token")
    assert bad.status_code == 404 and "链接无效" in bad.text
    missing = client.get(hooks.hook_path(task_id, result_id + 999))
    assert missing.status_code == 404
    assert client.get(EVENTS).json()["total"] == 2


def test_notification_list_unread_and_mark_seen(client):
    from app import hooks

    first_task, first_result = seed_company("任务甲", name="Atlas Dental")
    second_task, second_result = seed_company("任务乙", name="Berlin Coffee")
    for task_id, result_id in ((first_task, first_result), (second_task, second_result)):
        assert client.get(hooks.hook_path(task_id, result_id)).status_code == 200

    data = client.get(EVENTS).raise_for_status().json()
    assert data["unseen"] == 2 and data["total"] == 2
    by_task = {item["task_id"]: item for item in data["items"]}
    assert by_task[first_task]["task_title"] == "任务甲"
    assert by_task[second_task]["task_title"] == "任务乙"
    assert by_task[second_task]["company"] == "Berlin Coffee"
    assert [item["id"] for item in data["items"]] == sorted(
        (item["id"] for item in data["items"]), reverse=True)

    unread = client.get(f"{EVENTS}?unread=true").raise_for_status().json()
    assert unread["total"] == 2 and len(unread["items"]) == 2

    marked = client.post(SEEN, json={}).raise_for_status().json()
    assert marked["ok"] is True and marked["marked"] == 2 and marked["unseen"] == 0
    after = client.get(EVENTS).raise_for_status().json()
    assert after["unseen"] == 0 and all(item["seen"] for item in after["items"])
    assert client.get(f"{EVENTS}?unread=true").json()["items"] == []
    assert client.post(SEEN, json={}).json()["marked"] == 0

    # 来源任务被删除后仍保留回调记录，并标出任务已不存在
    client.delete(f"/api/tasks/{first_task}").raise_for_status()
    rows = {item["task_id"]: item for item in client.get(EVENTS).json()["items"]}
    assert rows[first_task]["task_exists"] is False and rows[first_task]["task_title"] == ""


def test_html_mail_makes_hook_text_clickable(client):
    from app import hooks, mail_accounts

    task_id, result_id = seed_company()
    hook_url = hooks.hook_url(task_id, result_id)
    body = f"Hello,\n\nWould you be open to a 15-minute demo?\n\n{mail_hook_line(hook_url)}\n\nBest regards,"
    account = {"email": "sales@example.com", "name": "Sales"}
    message = mail_accounts.build_message(account, {
        "recipient": "desk@atlasdental.test", "subject": "AI for Atlas Dental", "body": body,
    })
    assert [part.get_content_type() for part in message.walk()] == [
        "multipart/alternative", "text/plain", "text/html",
    ]
    plain = message.get_body(preferencelist=("plain",)).get_content()
    html = message.get_body(preferencelist=("html",)).get_content()
    assert hook_url in plain
    assert f'<a href="{hook_url}">click here to let us know</a>' in html
    assert "<script" not in html

    # 不含链接的正文保持纯文本，不额外生成 HTML 部分
    plain_only = mail_accounts.build_message(account, {
        "recipient": "desk@atlasdental.test", "subject": "Hi", "body": "Hello,\n\nBest regards,",
    })
    assert plain_only.get_content_type() == "text/plain"
