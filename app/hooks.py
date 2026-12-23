"""邮件意向钩子：公开回调地址、回调记录与后台通知列表。

钩子地址 ``/api/hook/<token>`` 公开可访问；token 用 base64url 编码
``task_id:result_id`` 并以本机密钥 HMAC 签名，命中即代表该企业有意向交谈。
``GET /api/hooks/events`` 供管理端轮询未读通知，``POST /api/hooks/events/seen``
在打开列表后把回调标为已读。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import os
import re
import secrets
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, Query, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from . import config, db

router = APIRouter(prefix="/api", tags=["Hooks"])

# 对外链接前缀；部署在公网域名/子路径时用环境变量 PUBLIC_BASE_URL 覆盖。
DEFAULT_BASE_URL = "http://127.0.0.1:8000"
MAX_ID = 2**63 - 1
_TOKEN_B64 = re.compile(r"[A-Za-z0-9_-]{4,64}")
_TASK_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_SUCCESS_TITLE = "Thank you"
_SUCCESS_EN = (
    "Thank you for your interest. We have received your message and "
    "will have our presales team contact you shortly."
)
_SUCCESS_ZH = "已收到您的意向，我们将通知相关售前人员尽快与您联系。"
_INVALID_EN = "This link is invalid or no longer available."
_INVALID_ZH = "链接无效或已失效。"


# ---------------------------------------------------------------- 地址与编码

def _secret() -> bytes:
    """本机签名密钥（data/hook_secret，首次使用时生成且仅本机可读）。"""
    path = Path(config.DATA_DIR) / "hook_secret"
    try:
        raw = path.read_bytes().strip()
        if len(raw) >= 16:
            return raw
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    candidate = secrets.token_hex(32).encode("ascii")
    try:
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raw = path.read_bytes().strip()
        if raw:
            return raw
        path.write_bytes(candidate)
        return candidate
    with os.fdopen(fd, "wb") as handle:
        handle.write(candidate)
    return candidate


def _sign(encoded: str) -> str:
    return hmac.new(_secret(), encoded.encode("ascii"), hashlib.sha256).hexdigest()[:16]


def make_token(task_id: str, result_id: int) -> str:
    """把任务 ID 与结果 ID 编码成带签名的 URL 安全 token。"""
    payload = f"{task_id}:{int(result_id)}".encode("utf-8")
    encoded = base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")
    return f"{encoded}.{_sign(encoded)}"


def parse_token(token: str) -> tuple[str, int] | None:
    """校验签名并还原 (task_id, result_id)；任何不合法输入返回 None。"""
    encoded, sep, sig = str(token or "").partition(".")
    if not sep or "." in sig or not sig or not _TOKEN_B64.fullmatch(encoded):
        return None
    if not hmac.compare_digest(sig, _sign(encoded)):
        return None
    try:
        raw = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return None
    task_id, colon, result = raw.partition(":")
    if not colon or not _TASK_ID.fullmatch(task_id) or not result.isdigit():
        return None
    result_id = int(result)
    if result_id <= 0 or result_id > MAX_ID:
        return None
    return task_id, result_id


def public_base_url() -> str:
    base = (os.getenv("PUBLIC_BASE_URL") or "").strip().rstrip("/")
    return base or DEFAULT_BASE_URL


def hook_path(task_id: str, result_id: int) -> str:
    return f"/api/hook/{make_token(task_id, result_id)}"


def hook_url(task_id: str, result_id: int) -> str:
    return f"{public_base_url()}{hook_path(task_id, result_id)}"


# ---------------------------------------------------------------- 回调记录

def _first_email(raw: Any) -> str:
    try:
        emails = json.loads(raw or "[]") if isinstance(raw, str) else raw
    except ValueError:
        return ""
    if not isinstance(emails, list):
        return ""
    return next((e.strip() for e in emails if isinstance(e, str) and e.strip()), "")


def record_event(token: str, task_id: str, result_id: int, *, ip: str = "",
                 user_agent: str = "", referer: str = "") -> dict | None:
    """记录一次钩子命中；任务或企业不存在时返回 None 且不落库。"""
    with db._db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            """SELECT r.name, r.emails, t.title, m.payload
               FROM results r JOIN tasks t ON t.id = r.task_id
               LEFT JOIN mail_versions m ON m.result_id = r.id AND m.current = 1
               WHERE r.id = ? AND r.task_id = ?""",
            (result_id, task_id),
        ).fetchone()
        if not row:
            return None
        mail: dict = {}
        if row["payload"]:
            try:
                parsed = json.loads(row["payload"])
                mail = parsed if isinstance(parsed, dict) else {}
            except ValueError:
                mail = {}
        recipient = str(mail.get("recipient") or "").strip() or _first_email(row["emails"])
        subject = str(mail.get("subject") or "").strip()
        company = str(row["name"] or "").strip()
        ts = db.now_iso()
        cur = conn.execute(
            """INSERT INTO mail_hook_events
               (token, task_id, result_id, company, recipient, subject, ip, user_agent, referer, seen, ts)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)""",
            (token[:200], task_id, result_id, company[:200], recipient[:254],
             subject[:200], ip[:80], user_agent[:300], referer[:300], ts),
        )
        event_id = int(cur.lastrowid)
    return {"id": event_id, "task_id": task_id, "result_id": result_id,
            "company": company, "recipient": recipient, "subject": subject,
            "task_title": row["title"] or "", "ts": ts}


def list_events(limit: int = 100, offset: int = 0, unread: bool = False) -> dict:
    where = "WHERE e.seen = 0" if unread else ""
    with db._db() as conn:
        total = int(conn.execute(
            f"SELECT COUNT(*) FROM mail_hook_events e {where}").fetchone()[0])
        unseen = int(conn.execute(
            "SELECT COUNT(*) FROM mail_hook_events WHERE seen = 0").fetchone()[0])
        rows = conn.execute(
            f"""SELECT e.*, COALESCE(t.title, '') AS task_title,
                       CASE WHEN t.id IS NULL THEN 0 ELSE 1 END AS task_exists
                FROM mail_hook_events e LEFT JOIN tasks t ON t.id = e.task_id
                {where} ORDER BY e.id DESC LIMIT ? OFFSET ?""",
            (limit, offset),
        ).fetchall()
    items = []
    for row in rows:
        item = dict(row)
        item["seen"] = bool(item["seen"])
        item["task_exists"] = bool(item["task_exists"])
        item["task_title"] = item.pop("task_title") or ""
        items.append(item)
    return {"items": items, "total": total, "unseen": unseen}


def count_unseen() -> int:
    with db._db() as conn:
        return int(conn.execute(
            "SELECT COUNT(*) FROM mail_hook_events WHERE seen = 0").fetchone()[0])


def mark_seen(ids: list[int] | None = None) -> int:
    """标记已读；ids 为 None 表示全部，空列表表示不标记任何记录。"""
    with db._db() as conn:
        if ids is None:
            cur = conn.execute("UPDATE mail_hook_events SET seen = 1 WHERE seen = 0")
        elif not ids:
            return 0
        else:
            marks = ",".join("?" for _ in ids)
            cur = conn.execute(
                f"UPDATE mail_hook_events SET seen = 1 WHERE seen = 0 AND id IN ({marks})",
                ids,
            )
        return int(cur.rowcount)


# ---------------------------------------------------------------- 页面

def _page(title: str, english: str, chinese: str, ok: bool = True) -> str:
    """自包含 HTML 结果页（无外链资源），用户点击钩子后看到。"""
    icon = "&#10003;" if ok else "!"
    accent = "#15803d" if ok else "#b45309"
    soft = "#dcfce7" if ok else "#fef3c7"
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow">
<title>{html.escape(title)}</title>
<style>
  :root {{ color-scheme: light; }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; min-height: 100vh; display: grid; place-items: center; padding: 24px;
    background: #f8fafc; color: #1e293b;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif; }}
  main {{ width: min(100%, 460px); background: #fff; border: 1px solid #e2e8f0; border-radius: 16px;
    padding: 36px 32px; box-shadow: 0 12px 32px rgba(15, 23, 42, 0.08); text-align: center; }}
  .icon {{ width: 52px; height: 52px; margin: 0 auto 18px; border-radius: 50%; display: grid;
    place-items: center; background: {soft}; color: {accent}; font-size: 26px; font-weight: 700; }}
  h1 {{ font-size: 22px; margin: 0 0 12px; }}
  p {{ margin: 8px 0; line-height: 1.65; color: #475569; font-size: 15px; }}
  p.zh {{ color: #64748b; font-size: 14px; }}
</style>
</head>
<body>
<main>
  <div class="icon" aria-hidden="true">{icon}</div>
  <h1>{html.escape(title)}</h1>
  <p>{html.escape(english)}</p>
  <p class="zh" lang="zh-CN">{html.escape(chinese)}</p>
</main>
</body>
</html>"""


def _client_ip(request: Request) -> str:
    forwarded = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
    if forwarded:
        return forwarded
    return request.client.host if request.client else ""


# ---------------------------------------------------------------- 路由

@router.get("/hook/{token}", response_class=HTMLResponse, summary="公开意向钩子回调")
def public_hook(token: str, request: Request) -> HTMLResponse:
    """收件人点击邮件链接/文字后打开：记录一次意向回调并展示确认页。"""
    headers = {"Cache-Control": "no-store", "X-Robots-Tag": "noindex, nofollow"}
    parsed = parse_token(token)
    if not parsed:
        return HTMLResponse(
            _page("Link unavailable", _INVALID_EN, _INVALID_ZH, ok=False),
            status_code=404, headers=headers,
        )
    task_id, result_id = parsed
    event = record_event(
        token, task_id, result_id,
        ip=_client_ip(request),
        user_agent=request.headers.get("user-agent", ""),
        referer=request.headers.get("referer", ""),
    )
    if not event:
        return HTMLResponse(
            _page("Link unavailable", _INVALID_EN, _INVALID_ZH, ok=False),
            status_code=404, headers=headers,
        )
    return HTMLResponse(_page(_SUCCESS_TITLE, _SUCCESS_EN, _SUCCESS_ZH), headers=headers)


class SeenBody(BaseModel, extra="forbid"):
    ids: list[int] | None = Field(default=None, max_length=500)


@router.get("/hooks/events", summary="意向回调通知列表")
def hook_events(
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    unread: bool = Query(False),
) -> dict[str, Any]:
    return list_events(limit=limit, offset=offset, unread=unread)


@router.post("/hooks/events/seen", summary="标记意向回调为已读")
def hook_events_seen(body: SeenBody | None = Body(default=None)) -> dict[str, Any]:
    if body is not None and body.ids is not None:
        marked = mark_seen([i for i in body.ids if 0 < i <= MAX_ID])
    else:
        marked = mark_seen()
    return {"ok": True, "marked": marked, "unseen": count_unseen()}
