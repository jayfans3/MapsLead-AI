"""离线契约测试：发送日历（时间段 / 防封号 / 每天发送量 / 发送方式）。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo

import pytest

API = "/api/auto-send/rules"
CALENDAR = "/api/auto-send/calendar"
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

        from fastapi.testclient import TestClient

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


def seed_company(industry="牙科", *, email="desk@atlasdental.test", name="Atlas Dental"):
    from app import db

    task = db.create_task("Calendar QA", "live", {}, 1, status="completed")
    db.insert_result(task["id"], {
        "place_key": f"cal-{task['id']}", "name": name, "category": "Dental clinic",
        "industry": industry, "address": "1 Sydney", "emails": [email] if email else [],
        "website": "https://atlasdental.test", "is_demo": 0,
        "ai_opportunities": ["预约提醒", "诊后回访", "咨询分流"],
        "positioning": "社区牙科诊所", "description": "提供牙齿护理及预约服务",
    })
    return task["id"], db.get_results(task["id"])[0]["id"]


def rule(**overrides) -> dict:
    data = {"industry": "牙科", "schedule_type": "interval", "interval_minutes": 30,
            "min_score": 60, "batch_size": 1, "account_id": ""}
    data.update(overrides)
    return data


# ------------------------------------------------------------------ 字段与校验

def test_new_fields_are_persisted_and_validated(client):
    created = client.post(API, json=rule(
        pick_strategy="random", send_window="na", anti_ban=True, daily_limit=5,
    )).raise_for_status().json()
    assert created["pick_strategy"] == "random"
    assert created["send_window"] == "na"
    assert created["anti_ban"] is True
    assert created["daily_limit"] == 5

    # 取值越界走 pydantic 校验（422），语义错误走 normalize_rule（400）
    assert client.post(API, json=rule(industry="餐饮", pick_strategy="lucky")).status_code == 422
    assert client.post(API, json=rule(industry="餐饮", send_window="moon")).status_code == 422
    assert client.post(API, json=rule(industry="餐饮", daily_limit=-1)).status_code == 422
    assert client.post(API, json=rule(industry="餐饮", daily_limit=9999)).status_code == 422
    assert client.post(API, json=rule(industry="餐饮", account_id="no-such-account")).status_code == 400


# ------------------------------------------------------------------ 时间段

def test_next_run_lands_inside_send_window(client):
    from app import auto_send

    now = datetime(2026, 12, 31, 2, 0, tzinfo=timezone.utc)  # 纽约前一天 21:00
    na = {"schedule_type": "interval", "interval_minutes": 60, "send_window": "na",
          "anti_ban": 0, "run_time": "09:00"}
    nxt = datetime.fromisoformat(auto_send.compute_next_run(na, now))
    local = nxt.astimezone(ZoneInfo("America/New_York"))
    assert local.hour >= 9 and local.hour < 18, local

    cn = dict(na, send_window="cn")
    local_cn = datetime.fromisoformat(auto_send.compute_next_run(cn, now)).astimezone(ZoneInfo("Asia/Shanghai"))
    assert local_cn.hour >= 9 and local_cn.hour < 18, local_cn


def test_anti_ban_jitters_the_interval(client):
    from app import auto_send

    now = datetime(2026, 12, 31, 2, 0, tzinfo=timezone.utc)
    base = {"schedule_type": "interval", "interval_minutes": 60, "send_window": "any",
            "anti_ban": 1, "run_time": "09:00"}
    gaps = set()
    for _ in range(12):
        nxt = datetime.fromisoformat(auto_send.compute_next_run(base, now))
        gaps.add(round((nxt - now).total_seconds() / 60))
    assert len(gaps) > 1, "防封号模式下间隔应当抖动"
    assert all(30 <= gap <= 90 for gap in gaps), gaps

    fixed = dict(base, anti_ban=0)
    gap_fixed = round((datetime.fromisoformat(auto_send.compute_next_run(fixed, now)) - now).total_seconds() / 60)
    assert gap_fixed == 60


def test_daily_anti_ban_jitters_inside_the_window(client):
    from app import auto_send

    now = datetime(2026, 12, 31, 2, 0, tzinfo=timezone.utc)
    rule = {"schedule_type": "daily", "run_time": "10:00", "send_window": "na",
            "anti_ban": 1, "interval_minutes": 60}
    times = set()
    for _ in range(12):
        nxt = datetime.fromisoformat(auto_send.compute_next_run(rule, now))
        local = nxt.astimezone(ZoneInfo("America/New_York"))
        assert 9 <= local.hour < 18, local
        times.add(local.strftime("%H:%M"))
    assert len(times) > 1, "每天定时在防封号模式下也应当零散抖动"


def test_daily_run_time_must_be_inside_the_window(client):
    bad = client.post(API, json=rule(schedule_type="daily", run_time="20:00", send_window="na"))
    assert bad.status_code == 400
    ok = client.post(API, json=rule(schedule_type="daily", run_time="10:00", send_window="na"))
    assert ok.status_code == 201


# ------------------------------------------------------------------ 每天发送量

def test_daily_limit_blocks_further_sends(client, monkeypatch):
    from app import mail_accounts

    sent = []
    monkeypatch.setattr(mail_accounts, "send_message",
                        lambda cfg, payload: sent.append((cfg["email"], payload["recipient"])))
    client.put(ACCOUNTS, json={"accounts": [account()]}).raise_for_status()
    seed_company()

    created = client.post(API, json=rule(daily_limit=1, batch_size=1)).raise_for_status().json()
    rule_id = created["id"]

    first = client.post(f"{API}/{rule_id}/run", json={"dry_run": False}).raise_for_status().json()
    assert first["sent"] == 1
    assert len(sent) == 1

    second = client.post(f"{API}/{rule_id}/run", json={"dry_run": False}).raise_for_status().json()
    assert second["sent"] == 0
    assert second["items"] and "上限" in second["items"][0]["message"]
    assert len(sent) == 1, "达到每天发送量上限后不应再发"

    state = client.get(f"{API}/{rule_id}").raise_for_status().json()
    assert state["sent_today"] == 1
    assert state["daily_limit"] == 1


# ------------------------------------------------------------------ 防封号间隔

def test_anti_ban_leaves_a_gap_between_two_sends_in_one_batch(client, monkeypatch):
    from app import auto_send, mail_accounts

    sent = []
    gaps = []
    monkeypatch.setattr(mail_accounts, "send_message",
                        lambda cfg, payload: sent.append(payload["recipient"]))
    monkeypatch.setattr(auto_send.time, "sleep", lambda seconds: gaps.append(seconds))
    client.put(ACCOUNTS, json={"accounts": [account()]}).raise_for_status()
    seed_company(name="Atlas Dental")
    seed_company(name="Atlas Dental Two", email="desk2@atlasdental.test")

    created = client.post(API, json=rule(
        anti_ban=True, batch_size=2, min_score=0, pick_strategy="sequential",
    )).raise_for_status().json()
    result = client.post(f"{API}/{created['id']}/run", json={"dry_run": False}).raise_for_status().json()
    assert result["sent"] == 2
    assert len(gaps) == 1, "防封号模式下两封信之间应当有间隔"
    assert 30 <= gaps[0] <= 90, gaps


# ------------------------------------------------------------------ 发送方式

def test_pick_strategy_orders_candidates(client):
    from app import auto_send

    rows = [{"id": 1}, {"id": 2}, {"id": 3}]
    assert auto_send._order_candidates(rows, "sequential") == rows
    shuffled = auto_send._order_candidates(rows, "random")
    assert sorted(r["id"] for r in shuffled) == [1, 2, 3]
    assert all(r in shuffled for r in rows)


# ------------------------------------------------------------------ 日历接口

def test_calendar_returns_real_schedule_and_counts(client, monkeypatch):
    from app import mail_accounts

    sent = []
    monkeypatch.setattr(mail_accounts, "send_message",
                        lambda cfg, payload: sent.append((cfg["email"], payload["recipient"])))
    client.put(ACCOUNTS, json={"accounts": [account()]}).raise_for_status()
    seed_company()

    created = client.post(API, json=rule(
        schedule_type="daily", run_time="10:00", send_window="na",
        daily_limit=3, pick_strategy="random",
    )).raise_for_status().json()
    client.post(f"{API}/{created['id']}/run", json={"dry_run": False}).raise_for_status()

    data = client.get(CALENDAR, params={"days": 3}).raise_for_status().json()
    assert data["timezone"]
    assert len(data["days"]) == 3
    assert data["days"][0]["is_today"] is True
    assert {w["id"] for w in data["windows"]} == {"any", "na", "cn"}

    entry = next(e for e in data["days"][0]["rules"] if e["rule_id"] == created["id"])
    assert entry["industry"] == "牙科"
    assert entry["send_window"] == "na"
    assert entry["timezone"] == "America/New_York"
    assert entry["sent"] == 1
    assert entry["daily_limit"] == 3
    assert entry["remaining"] == 2
    assert entry["planned"], "每天定时的规则应当有计划发送时刻"
    assert all(":" in t for t in entry["planned"])
    assert len(entry["planned"]) == 1, "每天定时的规则一天只有一个落点"


def test_calendar_is_empty_without_rules(client):
    data = client.get(CALENDAR, params={"days": 2}).raise_for_status().json()
    assert data["days"]
    assert all(day["rules"] == [] for day in data["days"])
