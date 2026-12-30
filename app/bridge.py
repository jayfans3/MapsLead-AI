"""WordPress subscription bridge: signed-token identity + read-only table lookup.

Core engineering is fully independent of HTTP: ``verify_token``, ``read_wp_user``,
``read_wp_orders``, ``resolve_subscription`` and ``quota_gate`` all return plain
structured dicts. HTTP routes at the bottom only validate input and forward.

Data facts come from the local WordPress MySQL tables (no REST round-trip):
  wp_options (maplead_bridge_secret), wp_users, wp_posts (shop_order),
  wp_postmeta, wp_woocommerce_order_items, wp_woocommerce_order_itemmeta,
  wp_postmeta (plan product: _maplead_plan / _maplead_quota / _maplead_period).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from . import config, db

DEFAULT_WP_CONFIG = "/usr/share/nginx/html/wp-config.php"
PAID_STATUSES = ("wc-completed", "wc-processing")
PERIOD_MONTHS = {"month": 1, "monthly": 1, "quarter": 3, "quarterly": 3, "year": 12, "yearly": 12}
FALLBACK_QUOTA = {"month": 50, "quarter": 150, "year": 600}
COOKIE_NAME = "ml_session"
TOKEN_TTL = 7200
_SECRET_CACHE: tuple[float, str] | None = None


# ------------------------------------------------------------------ WP MySQL (read-only)

def parse_wp_config(path: str | None = None) -> dict[str, str]:
    """Read DB constants from wp-config.php; env overrides take precedence."""
    candidate = Path(path or os.getenv("MAPLEAD_WP_CONFIG", DEFAULT_WP_CONFIG))
    out: dict[str, str] = {}
    if candidate.is_file():
        raw = candidate.read_text(encoding="utf-8", errors="replace")
        for key in ("DB_NAME", "DB_USER", "DB_PASSWORD", "DB_HOST"):
            m = re.search(r"define\s*\(\s*['\"]" + key + r"['\"]\s*,\s*'((?:\\.|[^'\\])*)'", raw)
            if m:
                out[key] = m.group(1).replace("\\'", "'").replace("\\\\", "\\")
    for key, env in (("DB_NAME", "MAPLEAD_WP_DB_NAME"), ("DB_USER", "MAPLEAD_WP_DB_USER"),
                     ("DB_PASSWORD", "MAPLEAD_WP_DB_PASSWORD"), ("DB_HOST", "MAPLEAD_WP_DB_HOST")):
        if os.getenv(env):
            out[key] = os.environ[env]
    return out


def _escape(value: Any) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, (int, float)):
        return str(int(value)) if isinstance(value, int) else str(value)
    s = str(value)
    try:
        import pymysql.converters  # type: ignore
        return "'" + pymysql.converters.escape_string(s) + "'"
    except Exception:
        return "'" + s.replace("\\", "\\\\").replace("'", "\\'") + "'"


def wp_query(sql: str, params: tuple[Any, ...] = (), *, wp_config: str | None = None) -> list[dict[str, Any]]:
    """Execute a SELECT against the WordPress database; return list of dict rows."""
    if not sql.lstrip().upper().startswith("SELECT"):
        raise ValueError("只读查表：仅允许 SELECT")
    conf = parse_wp_config(wp_config)
    for key in ("DB_NAME", "DB_USER", "DB_HOST"):
        if not conf.get(key):
            raise RuntimeError(f"缺少 WordPress DB 配置: {key}")
    host = conf["DB_HOST"]
    host_name, _, port = host.partition(":")
    port = port or "3306"
    try:
        import pymysql  # type: ignore
        conn = pymysql.connect(
            host=host_name, port=int(port), user=conf.get("DB_USER", ""),
            password=conf.get("DB_PASSWORD", ""), database=conf["DB_NAME"],
            charset="utf8mb4", connect_timeout=5, read_timeout=10,
        )
        try:
            with conn.cursor() as cur:
                interpolated = sql
                # Substitute placeholders only where values are trusted-typed/escaped.
                for value in params:
                    interpolated = interpolated.replace("%s", _escape(value), 1)
                cur.execute(interpolated)
                cols = [d[0] for d in (cur.description or [])]
                return [dict(zip(cols, row)) for row in cur.fetchall()]
        finally:
            conn.close()
    except ImportError:
        interpolated = sql
        for value in params:
            interpolated = interpolated.replace("%s", _escape(value), 1)
        env = dict(os.environ, MYSQL_PWD=conf.get("DB_PASSWORD", ""))
        proc = subprocess.run(
            ["mysql", "--batch", "--raw", "--skip-column-names",
             "-h", host_name, "-P", port, "-u", conf.get("DB_USER", ""), conf["DB_NAME"]],
            input=interpolated, capture_output=True, text=True, timeout=15, env=env,
        )
        if proc.returncode != 0:
            raise RuntimeError("WordPress 查表失败: " + proc.stderr.strip()[:200])
        lines = [line.split("\t") for line in proc.stdout.splitlines() if line]
        m = re.search(r"SELECT\s+(.+?)\s+FROM", sql, re.I | re.S)
        cols = [c.strip().split(" AS ")[-1].strip() for c in (m.group(1) if m else "").split(",")]
        return [dict(zip(cols, row)) for row in lines]


# ------------------------------------------------------------------ HMAC token

def _b64url_decode(raw: str) -> bytes:
    pad = "=" * (-len(raw) % 4)
    return base64.urlsafe_b64decode(raw + pad)


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def bridge_secret(*, force: bool = False, wp_config: str | None = None) -> str:
    """Read the shared HMAC secret from wp_options (created by Maplead_Token)."""
    global _SECRET_CACHE
    if not force and _SECRET_CACHE and _SECRET_CACHE[0] > time.time():
        return _SECRET_CACHE[1]
    rows = wp_query(
        "SELECT option_value FROM wp_options WHERE option_name = %s LIMIT 1",
        ("maplead_bridge_secret",), wp_config=wp_config,
    )
    secret = str(rows[0]["option_value"]) if rows else ""
    if len(secret) < 32:
        raise RuntimeError("WordPress 未初始化 maplead_bridge_secret")
    _SECRET_CACHE = (time.time() + 60.0, secret)
    return secret


def verify_token(token: str, *, secret: str | None = None, now_ts: int | None = None,
                 wp_config: str | None = None) -> dict[str, Any]:
    """Verify a WP-issued token; return its payload or raise ValueError."""
    if not token or "." not in token:
        raise ValueError("缺少 token")
    encoded, _, sig = token.partition(".")
    if not re.fullmatch(r"[A-Za-z0-9_-]{16,512}", encoded) or not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", sig):
        raise ValueError("token 格式无效")
    key = secret or bridge_secret(wp_config=wp_config)
    expected = _b64url_encode(hmac.new(key.encode("utf-8"), encoded.encode("ascii"), hashlib.sha256).digest())
    if not hmac.compare_digest(sig, expected):
        # Secret may have rotated on WP; refresh once before rejecting.
        if secret is None:
            key = bridge_secret(force=True, wp_config=wp_config)
            expected = _b64url_encode(hmac.new(key.encode("utf-8"), encoded.encode("ascii"), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, expected):
            raise ValueError("token 签名无效")
    try:
        payload = json.loads(_b64url_decode(encoded).decode("utf-8"))
    except Exception as exc:
        raise ValueError("token 内容无效") from exc
    if not isinstance(payload, dict):
        raise ValueError("token 内容无效")
    uid = int(payload.get("uid") or 0)
    exp = int(payload.get("exp") or 0)
    if uid <= 0 or payload.get("iss") != "soonzen-wp":
        raise ValueError("token 签发方无效")
    if exp < (now_ts if now_ts is not None else int(time.time())):
        raise ValueError("token 已过期")
    return {"uid": uid, "email": str(payload.get("email") or ""), "exp": exp}


# ------------------------------------------------------------------ WP table reads

def read_wp_user(uid: int) -> dict[str, Any] | None:
    rows = wp_query(
        "SELECT ID, user_login, user_email, display_name FROM wp_users WHERE ID = %s LIMIT 1",
        (int(uid),),
    )
    if not rows:
        return None
    row = rows[0]
    return {
        "wp_user_id": int(row["ID"]),
        "login": str(row["user_login"]),
        "email": str(row["user_email"]),
        "display_name": str(row["display_name"]),
    }


def _plan_meta(pid: int) -> dict[str, Any] | None:
    meta_rows = wp_query(
        """SELECT meta_key, meta_value FROM wp_postmeta
           WHERE post_id = %s AND meta_key IN ('_maplead_plan', '_maplead_quota', '_maplead_period')""",
        (int(pid),),
    )
    meta = {r["meta_key"]: r["meta_value"] for r in meta_rows}
    if meta.get("_maplead_plan") != "yes":
        return None
    return {
        "product_id": int(pid),
        "quota": int(meta.get("_maplead_quota") or 0),
        "period": str(meta.get("_maplead_period") or "month").lower(),
    }


def read_wp_orders(uid: int, limit: int = 50) -> list[dict[str, Any]]:
    """Read WooCommerce orders from HPOS first, falling back to legacy wp_posts."""
    lim = max(1, min(int(limit), 100))
    out: list[dict[str, Any]] = []
    try:
        hpos_rows = wp_query(
            """SELECT id, status, total_amount, date_created_gmt
               FROM wp_wc_orders
               WHERE customer_id = %s AND type = 'shop_order'
               ORDER BY id DESC LIMIT %s""",
            (int(uid), lim),
        )
    except RuntimeError:
        hpos_rows = None
    if hpos_rows is not None:
        for row in hpos_rows:
            oid = int(row["id"])
            items = wp_query(
                """SELECT oi.order_item_name, oim.meta_value AS product_id
                   FROM wp_woocommerce_order_items oi
                   JOIN wp_woocommerce_order_itemmeta oim ON oim.order_item_id = oi.order_item_id
                   WHERE oi.order_id = %s AND oi.order_item_type = 'line_item'
                     AND oim.meta_key = '_product_id'""",
                (oid,),
            )
            plans = []
            for item in items:
                pid = int(item.get("product_id") or 0)
                if pid <= 0:
                    continue
                plan = _plan_meta(pid)
                if plan:
                    plan["name"] = str(item.get("order_item_name") or "")
                    plans.append(plan)
            out.append({
                "order_id": oid,
                "status": str(row["status"]),
                "paid": str(row["status"]) in PAID_STATUSES,
                "date": str(row["date_created_gmt"] or ""),
                "total": str(row["total_amount"] or "0"),
                "plans": plans,
            })
        return out

    rows = wp_query(
        """SELECT p.ID, p.post_date, p.post_status,
                  (SELECT pm.meta_value FROM wp_postmeta pm
                   WHERE pm.post_id = p.ID AND pm.meta_key = '_order_total' LIMIT 1) AS total
           FROM wp_posts p
           WHERE p.post_type = 'shop_order'
             AND p.post_status IN ('wc-completed', 'wc-processing', 'wc-pending', 'wc-on-hold', 'wc-failed', 'wc-cancelled')
             AND EXISTS (SELECT 1 FROM wp_postmeta cm
                         WHERE cm.post_id = p.ID AND cm.meta_key = '_customer_user' AND cm.meta_value = %s)
           ORDER BY p.ID DESC LIMIT %s""",
        (int(uid), lim),
    )
    for row in rows:
        oid = int(row["ID"])
        items = wp_query(
            """SELECT oi.order_item_name, oim.meta_key, oim.meta_value
               FROM wp_woocommerce_order_items oi
               JOIN wp_woocommerce_order_itemmeta oim ON oim.order_item_id = oi.order_item_id
               WHERE oi.order_id = %s AND oi.order_item_type = 'line_item'
                 AND oim.meta_key IN ('_product_id', '_variation_id')""",
            (oid,),
        )
        plans = []
        for item in items:
            if item["meta_key"] == "_product_id" and int(item["meta_value"] or 0) > 0:
                plan = _plan_meta(int(item["meta_value"]))
                if plan:
                    plan["name"] = str(item["order_item_name"])
                    plans.append(plan)
        out.append({
            "order_id": oid,
            "status": str(row["post_status"]),
            "paid": str(row["post_status"]) in PAID_STATUSES,
            "date": str(row["post_date"]),
            "total": str(row["total"] or "0"),
            "plans": plans,
        })
    return out


def _add_months(dt: datetime, months: int) -> datetime:
    month = dt.month - 1 + months
    year = dt.year + month // 12
    month = month % 12 + 1
    day = min(dt.day, [31, 29 if year % 4 == 0 and (year % 100 != 0 or year % 400 == 0) else 28,
                       31, 30, 31, 30, 31, 31, 30, 31, 30, 31][month - 1])
    return dt.replace(year=year, month=month, day=day)


def _parse_wp_date(raw: str) -> datetime:
    try:
        return datetime.strptime(raw[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return datetime.now(timezone.utc)


def resolve_subscription(uid: int, *, now_dt: datetime | None = None) -> dict[str, Any]:
    """Resolve the active plan from paid WooCommerce orders (table lookup only)."""
    now = now_dt or datetime.now(timezone.utc)
    orders = read_wp_orders(uid)
    active: dict[str, Any] | None = None
    for order in orders:
        if not order["paid"] or not order["plans"]:
            continue
        plan = order["plans"][0]
        start = _parse_wp_date(order["date"])
        months = PERIOD_MONTHS.get(plan["period"], 1)
        end = _add_months(start, months)
        if end < now:
            continue
        quota = plan["quota"] or FALLBACK_QUOTA.get(plan["period"], 50)
        active = {
            "order_id": order["order_id"],
            "plan": plan["name"] or f"Plan #{plan['product_id']}",
            "product_id": plan["product_id"],
            "period": plan["period"],
            "quota_total": quota,
            "period_start": start.isoformat(timespec="seconds"),
            "period_end": end.isoformat(timespec="seconds"),
            "paid_at": order["date"],
            "amount": order["total"],
        }
        break
    return {
        "active": active is not None,
        "plan": active,
        "orders_count": len(orders),
        "paid_orders": sum(1 for o in orders if o["paid"]),
        "orders": orders[:10],
    }


def usage_for_owner(uid: int, start: str, end: str) -> dict[str, Any]:
    """Count live tasks in the billing window from the app's own SQLite records."""
    with db._db() as conn:
        rows = conn.execute(
            """SELECT COUNT(*) AS total,
                      SUM(CASE WHEN mode='live' THEN 1 ELSE 0 END) AS live,
                      SUM(CASE WHEN mode='demo' THEN 1 ELSE 0 END) AS demo
               FROM tasks WHERE owner_id = ? AND created_at >= ? AND created_at <= ?""",
            (str(uid), start, end),
        ).fetchone()
    return {
        "tasks": int(rows["total"] or 0),
        "live_tasks": int(rows["live"] or 0),
        "demo_tasks": int(rows["demo"] or 0),
    }


def quota_gate(uid: int, *, demo: bool = False) -> dict[str, Any]:
    """Per-user paywall: live tasks need an active paid WP plan with remaining quota."""
    if demo:
        return {"allowed": True, "reason": "DEMO_EXEMPT", "detail": "离线演示不受订阅额度限制"}
    sub = resolve_subscription(uid)
    plan = sub["plan"]
    if not plan:
        return {
            "allowed": False, "reason": "NO_ACTIVE_PLAN",
            "detail": "没有生效的订阅套餐，请先在独立站购买套餐。",
            "subscription": sub,
        }
    usage = usage_for_owner(uid, plan["period_start"], plan["period_end"])
    remain = max(0, int(plan["quota_total"]) - usage["live_tasks"])
    if remain <= 0:
        return {
            "allowed": False, "reason": "QUOTA_EXHAUSTED",
            "detail": "本计费周期任务额度已用完，请升级套餐或等待下个周期。",
            "subscription": sub, "usage": usage, "quota_remain": 0,
        }
    return {
        "allowed": True, "reason": "OK", "detail": "额度充足",
        "subscription": sub, "usage": usage, "quota_remain": remain,
    }


# ------------------------------------------------------------------ HTTP identity

def _token_from_request(request: Request) -> str:
    q = request.query_params.get("token")
    if q:
        return q
    return request.cookies.get(COOKIE_NAME, "")


def identity_from_request(request: Request) -> dict[str, Any]:
    """Resolve subscriber identity; Basic Auth stays available for administration."""
    if request.headers.get("authorization", "").lower().startswith("basic "):
        return {"mode": "admin", "uid": 0, "email": ""}
    raw = _token_from_request(request)
    if not raw:
        return {"mode": "anonymous", "uid": 0, "email": ""}
    try:
        payload = verify_token(raw)
    except ValueError:
        return {"mode": "anonymous", "uid": 0, "email": ""}
    return {"mode": "subscriber", "uid": payload["uid"], "email": payload["email"], "exp": payload["exp"]}


def require_subscriber(request: Request) -> dict[str, Any]:
    ident = identity_from_request(request)
    if ident["mode"] != "subscriber":
        raise HTTPException(status_code=401, detail="请从独立站 Dashboard 打开工作台")
    return ident


def set_session_cookie(response: RedirectResponse, token: str) -> None:
    secure = os.getenv("PUBLIC_BASE_URL", "").startswith("https://")
    response.set_cookie(
        COOKIE_NAME, token, max_age=TOKEN_TTL, httponly=True,
        samesite="lax", secure=secure, path="/",
    )


class ChatIn(BaseModel, extra="forbid"):
    message: str = Field(min_length=1, max_length=2000)


router = APIRouter(prefix="/api", tags=["Bridge"])


@router.get("/me", summary="当前 WP 用户、订阅套餐与配额")
def api_me(request: Request) -> dict[str, Any]:
    ident = identity_from_request(request)
    if ident["mode"] == "admin":
        return {"authenticated": True, "mode": "admin", "user": None, "subscription": None, "quota": None}
    if ident["mode"] != "subscriber":
        return {"authenticated": False, "mode": "anonymous", "user": None, "subscription": None, "quota": None}
    uid = ident["uid"]
    user = read_wp_user(uid)
    sub = resolve_subscription(uid)
    gate = quota_gate(uid)
    plan = sub["plan"]
    usage = usage_for_owner(uid, plan["period_start"], plan["period_end"]) if plan else {"tasks": 0, "live_tasks": 0, "demo_tasks": 0}
    return {
        "authenticated": True,
        "mode": "subscriber",
        "wp_user_id": uid,
        "user": user,
        "subscription": sub,
        "quota": {
            "plan": plan["plan"] if plan else None,
            "period": plan["period"] if plan else None,
            "quota_total": plan["quota_total"] if plan else 0,
            "quota_used": usage["live_tasks"],
            "quota_remain": gate.get("quota_remain", 0),
            "period_start": plan["period_start"] if plan else None,
            "period_end": plan["period_end"] if plan else None,
            "allowed": gate["allowed"],
            "reason": gate["reason"],
        },
    }


@router.get("/bridge/orders", summary="只读查询当前 WP 用户的订单")
def api_orders(request: Request) -> dict[str, Any]:
    ident = require_subscriber(request)
    return {"items": read_wp_orders(ident["uid"])}


@router.post("/chat", summary="AgentChat — 基于当前工作台任务与订阅的助手")
def api_chat(body: ChatIn, request: Request) -> dict[str, Any]:
    ident = identity_from_request(request)
    if ident["mode"] == "anonymous":
        raise HTTPException(status_code=401, detail="请从独立站 Dashboard 打开工作台")
    msg = body.message.strip()
    uid = ident["uid"]
    tasks = db.list_tasks(10, owner_id=str(uid)) if uid else db.list_tasks(10)
    sub = resolve_subscription(uid) if uid else None
    plan = sub["plan"] if sub else None
    context = {
        "tasks": [{"id": t["id"], "title": t["title"], "status": t["status"], "mode": t["mode"]} for t in tasks],
        "plan": plan["plan"] if plan else None,
        "quota_remain": quota_gate(uid).get("quota_remain") if uid else None,
    }
    settings = config.load_settings()
    use_llm = config.llm_configured(settings)
    system = (
        "你是 MapsLead AI 工作台里的 AgentChat 助手。用简洁、诚实的话回答用户关于 Google Maps "
        "线索采集、冷邮件、内容创作、任务进度、套餐与配额的问题。不要编造任务结果、客户数量或 "
        "未配置的功能。当前工作台上下文：" + json.dumps(context, ensure_ascii=False)
    )
    try:
        if not use_llm:
            raise RuntimeError("LLM 未配置")
        import httpx
        base = settings["base_url"].rstrip("/")
        headers = {"Content-Type": "application/json"}
        if not config.internal_endpoint(base) and settings.get("api_key"):
            headers["Authorization"] = "Bearer " + settings["api_key"]
        with httpx.Client(timeout=20.0, trust_env=False) as client:
            resp = client.post(
                base + "/chat/completions",
                headers=headers,
                json={"model": settings.get("model") or config.OPENAI_MODEL,
                      "messages": [{"role": "system", "content": system},
                                   {"role": "user", "content": msg}]},
            )
        resp.raise_for_status()
        data = resp.json()
        reply = data["choices"][0]["message"]["content"].strip()
        return {"reply": reply, "source": "LLM", "context": context}
    except Exception:
        live = sum(1 for t in tasks if t["mode"] == "live")
        demo = sum(1 for t in tasks if t["mode"] == "demo")
        lines = [
            "当前工作台数据（本地统计，未调用大模型）：",
            f"最近任务 {len(tasks)} 条（真实采集 {live}，离线演示 {demo}）。",
        ]
        if plan:
            lines.append(f"生效套餐：{plan['plan']}，周期 {plan['period_start'][:10]} ~ {plan['period_end'][:10]}，剩余任务额度 {context['quota_remain']}。")
        else:
            lines.append("暂无生效订阅套餐；请先在独立站购买套餐后回到工作台。")
        if "配额" in msg or "额度" in msg or "套餐" in msg:
            lines.append("可在独立站 Dashboard & Orders 查看订单与升级套餐。")
        else:
            lines.append("可先在左侧填写关键词与地区运行 Google Maps 采集，再到 Mail Task 审核与发送冷邮件。")
        return {"reply": "\n".join(lines), "source": "LOCAL", "context": context}
