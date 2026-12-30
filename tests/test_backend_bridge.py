"""WP subscription bridge — signed token, read-only table lookup, per-user quota."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import tempfile
import time
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app import bridge, db


def make_token(secret: str, uid: int = 7, email: str = "buyer@example.com", exp: int | None = None) -> str:
    payload = {
        "uid": uid,
        "email": email,
        "exp": exp or int(time.time()) + 3600,
        "nonce": "abc123",
        "iss": "soonzen-wp",
    }
    encoded = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    sig = base64.urlsafe_b64encode(
        hmac.new(secret.encode(), encoded.encode(), hashlib.sha256).digest()
    ).decode().rstrip("=")
    return encoded + "." + sig


SECRET = "test-secret-" + "x" * 40


def fresh_dir() -> str:
    return tempfile.mkdtemp(prefix="mlbridge-", dir="/tmp")


def test_token_verification():
    tok = make_token(SECRET)
    assert bridge.verify_token(tok, secret=SECRET)["uid"] == 7
    with pytest.raises(ValueError):
        bridge.verify_token(make_token(SECRET, exp=int(time.time()) - 10), secret=SECRET)
    with pytest.raises(ValueError):
        bridge.verify_token(make_token("other-" + "y" * 40), secret=SECRET)
    with pytest.raises(ValueError):
        bridge.verify_token("bad", secret=SECRET)


def test_resolve_subscription_and_quota(monkeypatch):
    monkeypatch.setenv("MAPS_DATA_DIR", fresh_dir())
    db.init_db()
    secret = SECRET
    now = datetime.now(timezone.utc)
    start = now.replace(day=1, hour=8, minute=0, second=0, microsecond=0)
    order_date = start.strftime("%Y-%m-%d %H:%M:%S")

    tables = {
        "options": [{"option_value": secret}],
        "users": [{"ID": 7, "user_login": "buyer", "user_email": "buyer@example.com", "display_name": "Buyer"}],
        "orders": [{
            "ID": 901, "post_date": order_date, "post_status": "wc-completed", "total": "49.00",
        }],
        "items": [
            {"order_item_name": "Starter", "meta_key": "_product_id", "meta_value": "5001"},
        ],
        "meta": [
            {"meta_key": "_maplead_plan", "meta_value": "yes"},
            {"meta_key": "_maplead_quota", "meta_value": "2"},
            {"meta_key": "_maplead_period", "meta_value": "month"},
        ],
    }

    def fake_query(sql, params=(), **kwargs):
        if "wp_wc_orders" in sql:
            raise RuntimeError("HPOS not present in fixture")
        if "wp_options" in sql:
            return tables["options"]
        if "wp_users" in sql:
            return [r for r in tables["users"] if r["ID"] == params[0]]
        if "FROM wp_posts p" in sql:
            return tables["orders"] if params[0] == 7 else []
        if "wp_woocommerce_order_items" in sql:
            return tables["items"]
        if "FROM wp_postmeta" in sql:
            return tables["meta"]
        return []

    monkeypatch.setattr(bridge, "wp_query", fake_query)
    assert bridge.verify_token(make_token(secret))["uid"] == 7
    sub = bridge.resolve_subscription(7)
    assert sub["active"] is True
    assert sub["plan"]["plan"] == "Starter"
    assert sub["plan"]["quota_total"] == 2

    gate = bridge.quota_gate(7)
    assert gate["allowed"] is True and gate["quota_remain"] == 2
    db.create_task("t1", "live", {}, 1, owner_id="7", status="completed")
    assert bridge.quota_gate(7)["quota_remain"] == 1
    db.create_task("t2", "live", {}, 1, owner_id="7", status="completed")
    denied = bridge.quota_gate(7)
    assert denied["allowed"] is False and denied["reason"] == "QUOTA_EXHAUSTED"
    # Other user's tasks do not consume uid 7 quota
    db.create_task("t3", "live", {}, 1, owner_id="8", status="completed")
    assert bridge.quota_gate(7)["allowed"] is False
    assert bridge.quota_gate(8)["reason"] == "NO_ACTIVE_PLAN"
    # Demo is exempt
    assert bridge.quota_gate(7, demo=True)["reason"] == "DEMO_EXEMPT"


def test_http_identity_and_chat(monkeypatch):
    monkeypatch.setenv("MAPS_DATA_DIR", fresh_dir())
    db.init_db()
    monkeypatch.setattr(bridge, "wp_query", lambda sql, params=(), **kw: (
        [{"option_value": SECRET}] if "wp_options" in sql else
        [{"ID": 7, "user_login": "buyer", "user_email": "buyer@example.com", "display_name": "Buyer"}] if "wp_users" in sql else []
    ))
    from app import config
    monkeypatch.setattr(config, "load_settings", lambda: {"base_url": "", "model": "", "api_key": ""})
    monkeypatch.setenv("MAPLEAD_REQUIRE_WP_TOKEN", "1")
    from app.main import app
    client = TestClient(app)
    tok = make_token(SECRET)

    r0 = client.get("/", follow_redirects=False)
    assert r0.status_code == 302 and "soonzen.com/dashboard" in r0.headers["location"]
    r = client.get("/", params={"token": tok}, follow_redirects=False)
    assert r.status_code == 302 and "ml_session=" in r.headers.get("set-cookie", "")
    cookie = client.cookies.get("ml_session")
    assert cookie == tok
    me = client.get("/api/me")
    assert me.status_code == 200 and me.json()["wp_user_id"] == 7
    assert me.json()["subscription"]["active"] is False
    chat = client.post("/api/chat", json={"message": "我的额度是多少？"})
    assert chat.status_code == 200 and chat.json()["reply"]
    assert client.get("/api/tasks/abcdef").status_code == 404
