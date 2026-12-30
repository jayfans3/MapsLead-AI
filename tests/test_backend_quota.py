"""本地用量与配额引擎、API 闸门与前端静态契约测试（全离线）。"""
from __future__ import annotations

import re
import shutil
import subprocess
from datetime import date, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "app" / "static"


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
    return tmp_path


def _seed(db, *, mode="live", created_at=None, task_id=None, place=True, sent=False):
    task = db.create_task("测试任务", mode, {}, 1, status="completed")
    if created_at or task_id:
        with db._db() as conn:
            conn.execute(
                "UPDATE tasks SET id = COALESCE(?, id), created_at = COALESCE(?, created_at) WHERE id = ?",
                (task_id, created_at, task["id"]),
            )
    tid = task_id or task["id"]
    if place:
        with db._db() as conn:
            conn.execute(
                """INSERT OR IGNORE INTO results (task_id, place_key, name, emails, created_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (tid, f"pk-{tid}", "Acme", '["a@b.com"]' if mode == "live" else "[]",
                 created_at or db.now_iso()),
            )
    if sent:
        with db._db() as conn:
            conn.execute(
                """INSERT INTO auto_send_logs (rule_id, result_id, task_id, company, industry,
                                               recipient, score, status, message, sent_from, ts)
                   VALUES (1, NULL, ?, 'Acme', 'coffee', 'a@b.com', 90, 'sent', '', '', ?)""",
                (tid, created_at or db.now_iso()),
            )
    return tid


# ---------------------------------------------------------------- core engine

def test_period_bounds_month_quarter_year():
    from app import quota

    s, e = quota.period_bounds("MONTHLY", start=date(2026, 12, 30))
    assert str(s) == "2026-12-01 00:00:00+00:00"
    assert str(e) == "2026-12-31 23:59:59+00:00"

    s, e = quota.period_bounds("QUARTERLY", start=date(2026, 11, 5))
    assert str(s) == "2026-10-01 00:00:00+00:00"
    assert str(e) == "2026-12-31 23:59:59+00:00"

    s, e = quota.period_bounds("YEARLY", start=date(2026, 5, 1))
    assert str(s) == "2026-01-01 00:00:00+00:00"
    assert str(e) == "2026-12-31 23:59:59+00:00"

    with pytest.raises(quota.QuotaError):
        quota.period_bounds("WEEKLY")


def test_usage_snapshot_counts_only_real_records_in_window(isolated):
    from app import db, quota

    policy = quota.ensure_policy()
    assert policy["enabled"] == 0 and policy["quota_total"] == 0
    assert policy["sub_type"] == "MONTHLY"

    past = "2020-01-15T10:00:00+00:00"
    _seed(db, created_at=past, task_id="old1", sent=True)
    _seed(db, task_id="new1", sent=True)
    _seed(db, mode="demo", task_id="newdemo")

    snap = quota.usage_snapshot(policy)
    assert snap["tasks"] == 2
    assert snap["live_tasks"] == 1
    assert snap["demo_tasks"] == 1
    assert snap["places"] == 2
    assert snap["emails"] == 1
    assert snap["sent"] == 1
    assert snap["period_start"] == policy["period_start"]

    stats = quota.overview_stats()
    assert stats["tasks_total"] == 3
    assert stats["live_tasks"] == 2
    assert stats["demo_tasks"] == 1
    assert stats["sent_total"] == 2
    assert stats["rules_active"] == 0


def test_paywall_exhaustion_demo_exemption_and_reset(isolated):
    from app import db, quota

    quota.update_policy(enabled=True, quota_total=2, sub_type="MONTHLY")
    gate = quota.paywall(demo=False)
    assert gate["allowed"] is True and gate["reason"] == "OK"

    _seed(db, task_id="t1")
    _seed(db, task_id="t2")
    assert quota.usage_snapshot(quota.ensure_policy())["quota_remain"] == 0

    blocked = quota.paywall(demo=False)
    assert blocked["allowed"] is False
    assert blocked["reason"] == "QUOTA_EXHAUSTED"
    assert "额度已用完" in blocked["detail"]
    assert quota.paywall(demo=True)["allowed"] is True
    assert quota.paywall(demo=True)["reason"] == "DEMO_EXEMPT"
    assert any(e["kind"] == "PAYWALL_DENY" for e in quota.list_events())

    before = quota.usage_snapshot(quota.ensure_policy())
    snapshot = quota.reset_quota()
    assert snapshot["quota_used"] == 0
    assert snapshot["quota_remain"] == 2
    # 关键：手工重置必须重开一个新窗口，窗口起点晚于刚才的用量
    assert snapshot["period_start"] > before["period_start"]
    assert snapshot["period_start"] >= db.now_iso()
    assert quota.paywall(demo=False)["allowed"] is True
    assert any(e["kind"] == "QUOTA_RESET" for e in quota.list_events())


def test_roll_period_if_due_advances_window(isolated):
    from app import db, quota

    policy = quota.ensure_policy()
    past_end = (quota.now() - timedelta(days=2)).isoformat(timespec="seconds")
    with db._db() as conn:
        conn.execute("UPDATE quota_policy SET period_end = ? WHERE id = 1", (past_end,))
    rolled = quota.roll_period_if_due(quota.ensure_policy())
    assert rolled["period_end"] > past_end
    assert rolled["period_start"] <= db.now_iso() <= rolled["period_end"]
    assert any("周期自动翻页" in e["detail"] for e in quota.list_events())


# ---------------------------------------------------------------- HTTP API

def test_api_quota_contract_and_task_gate(isolated, monkeypatch):
    from fastapi.testclient import TestClient

    import app.main as main
    from app import db, quota
    from app.manager import TaskManager

    async def _noop_submit(self, task_id, **kwargs):
        return None

    monkeypatch.setattr(TaskManager, "submit", _noop_submit)
    main.reset_google_cache()

    with TestClient(main.app) as client:
        data = client.get("/api/quota").json()
        assert set(("policy", "usage", "stats", "paywall", "events")) <= set(data)
        assert data["paywall"]["allowed"] is True

        res = client.put("/api/quota/policy", json={"enabled": True, "quota_total": 1, "sub_type": "QUARTERLY"})
        assert res.status_code == 200
        assert res.json()["policy"]["sub_type"] == "QUARTERLY"
        assert res.json()["policy"]["quota_total"] == 1

        _seed(db, task_id="q1")
        assert client.get("/api/quota").json()["usage"]["quota_remain"] == 0

        denied = client.post("/api/tasks", json={"queries": ["coffee shops in Berlin"]})
        assert denied.status_code == 402
        assert "额度已用完" in denied.json()["detail"]

        demo = client.post("/api/tasks", json={"demo": True})
        assert demo.status_code == 201
        assert demo.json()["mode"] == "demo"

        reset = client.post("/api/quota/reset")
        assert reset.status_code == 200
        assert reset.json()["usage"]["quota_remain"] == 1
        assert client.post("/api/tasks", json={"queries": ["coffee shops in Berlin"]}).status_code == 201

        events = client.get("/api/quota/events?limit=10").json()
        assert events["items"]
        assert "kind" in events["items"][0]

        bad = client.put("/api/quota/policy", json={"quota_total": -1})
        assert bad.status_code == 422


# ---------------------------------------------------------------- frontend contract

def test_quota_frontend_assets_and_contract():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    js = (STATIC / "quota.js").read_text(encoding="utf-8")
    app_js = (STATIC / "app.js").read_text(encoding="utf-8")
    css = (STATIC / "styles.css").read_text(encoding="utf-8")

    assert 'src="static/quota.js"' in html
    assert 'id="quotaPanel"' in html
    assert "window.initQuota?.(" in app_js
    assert ".quota-cards" in css and ".quota-bar" in css
    assert not re.search(r"url\(\s*['\"]?\s*(?:https?:)?//", css, re.I)

    ids = set(re.findall(r"\$\('([A-Za-z0-9_]+)'\)", js))
    assert ids
    missing = [i for i in ids if f'id="{i}"' not in html]
    assert not missing, f"quota.js 引用了 index.html 不存在的 id: {missing}"

    assert "const API = '/api/quota';" in js
    assert "`${API}/policy`" in js and "`${API}/reset`" in js
    from app.quota import router as quota_router

    routes = {getattr(r, "path", "") for r in quota_router.routes}
    for p in ("/api/quota", "/api/quota/policy", "/api/quota/reset", "/api/quota/events"):
        assert p in routes, f"后端缺少 {p}"
    import app.main as main

    assert quota_router in [getattr(r, "original_router", None) for r in main.app.routes]
    assert "innerHTML" not in js, "quota.js 不应使用 innerHTML 拼接 API 文本"

    node = shutil.which("node")
    if node:
        proc = subprocess.run([node, "--check", str(STATIC / "quota.js")], capture_output=True, text=True, timeout=60)
        assert proc.returncode == 0, proc.stderr or proc.stdout
