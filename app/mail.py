"""Task-scoped, locally reviewed drafts; SMTP only for approved live drafts.

The core send function is shared by the manual review endpoint and the
industry auto-send scheduler so both enforce the same version check,
demo guard and transactional version write.
"""
from __future__ import annotations

import asyncio
import inspect
import json
import re
import threading
import time
from typing import Annotated, Callable, Literal

from fastapi import APIRouter, Body, HTTPException, Path
from pydantic import BaseModel, Field

from . import db, hooks, mail_accounts, mail_content, mail_oauth
from .schemas import MailAccountList, MailAccountTest, SendMail

router = APIRouter(prefix="/api", tags=["Mail"])
MAX_ID = 2**63 - 1
EDIT_FIELDS = ("recipient", "subject", "body", "solution", "pitch", "example")


class MailFlowError(HTTPException):
    """Domain error raised by reusable mail operations (HTTP status + Chinese detail)."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(status_code, detail)


class Batch(BaseModel, extra="forbid"):
    result_ids: list[Annotated[int, Field(strict=True, gt=0, le=MAX_ID)]] = Field(
        min_length=1, max_length=50
    )


class Change(BaseModel, extra="forbid"):
    version: int = Field(strict=True, gt=0)


class Edit(Change):
    action: Literal["edit"]
    recipient: str
    subject: str
    body: str
    solution: str
    pitch: str
    example: str


class Review(Change):
    action: Literal["approve", "optimize"]


class Feedback(Change):
    action: Literal["feedback"]
    feedback: Literal["none", "sent", "positive", "negative", "meeting"]
    note: str


def _read(row) -> dict:
    return dict(json.loads(row["payload"]), result_id=row["id"], version=row["version"])


def _write(conn, mail: dict) -> None:
    payload = mail.copy()
    result_id, version = payload.pop("result_id"), payload.pop("version")
    conn.execute(
        "INSERT INTO mail_versions(result_id, version, current, payload) VALUES (?, ?, 1, ?)",
        (result_id, version, json.dumps(payload, ensure_ascii=False)),
    )


def _place(row) -> dict:
    place = db._result_row(row)
    place.pop("payload")
    place.pop("version")
    return place


def _draft(place: dict, fields: dict, version: int) -> dict:
    content = {key: fields[key] for key in EDIT_FIELDS}
    return dict(content, **mail_content.evaluate(place, content), result_id=place["id"],
                version=version, status="draft", feedback="none", note="")


def _validate_approval(mail: dict) -> None:
    if not all(mail[key].strip() for key in EDIT_FIELDS):
        raise HTTPException(400, "请先填写收件人、主题、正文、方案、话术和模拟案例")
    if re.search(r"[\x00-\x1f\x7f]", mail["subject"]):
        raise HTTPException(400, "邮件主题不能包含换行或控制字符")
    local, _, domain = mail["recipient"].partition("@")
    if (len(mail["recipient"]) > 254 or len(local) > 64
            or not re.fullmatch(r"[\w+-]+(?:\.[\w+-]+)*", local, re.ASCII)
            or "." not in domain
            or not all(re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", part)
                       for part in domain.split("."))):
        raise HTTPException(400, "请填写单个有效邮箱")


_PAGE_MAX = 500


def _filter_clause(q: str, email: str, rating: str, status: str) -> tuple[str, list]:
    """把前端的筛选条件翻成 SQL。空条件返回空片段。"""
    where, args = ["r.task_id=?"], []
    if q:
        like = f"%{q}%"
        where.append("(r.name LIKE ? OR r.industry LIKE ? OR r.address LIKE ?)")
        args += [like, like, like]
    if email == "yes":
        where.append("(r.emails IS NOT NULL AND TRIM(r.emails) NOT IN ('', '[]'))")
    elif email == "no":
        where.append("(r.emails IS NULL OR TRIM(r.emails) IN ('', '[]'))")
    if rating:
        where.append("r.rating >= ?")
        args.append(float(rating))
    if status:
        where.append("COALESCE(json_extract(m.payload,'$.status'),'new') = ?")
        args.append(status)
    return " AND ".join(where), args


@router.get("/tasks/{task_id}/mail")
def candidates(task_id: str, limit: int = 0, offset: int = 0,
               q: str = "", email: str = "", rating: str = "", status: str = "") -> dict:
    """候选企业列表。limit=0 表示不限（兼容旧调用）；带 limit 时只回一页并给出命中总数。"""
    try:
        limit = max(0, min(int(limit), _PAGE_MAX))
        offset = max(0, int(offset))
        rating_value = float(rating) if rating else None
    except (TypeError, ValueError):
        raise HTTPException(400, "分页或筛选参数不合法")
    clause, args = _filter_clause(q, email, rating_value, status)
    args = [task_id] + args
    sql_from = ("FROM results r LEFT JOIN mail_versions m ON m.result_id=r.id AND m.current=1 "
                f"WHERE {clause}")
    with db._db() as conn:
        conn.execute("BEGIN")
        task = conn.execute("SELECT mode FROM tasks WHERE id=?", (task_id,)).fetchone()
        if not task:
            raise HTTPException(404, "任务不存在")
        total = conn.execute(f"SELECT COUNT(*) {sql_from}", args).fetchone()[0]
        all_count = conn.execute(
            "SELECT COUNT(*) FROM results r WHERE r.task_id=?", (task_id,)
        ).fetchone()[0]
        page = f" LIMIT {limit} OFFSET {offset}" if limit else ""
        rows = conn.execute(
            f"""SELECT r.id, r.name, r.industry, r.address, r.emails, r.rating, r.reviews,
                       r.ai_opportunities, r.is_demo, m.version, m.payload
                {sql_from} ORDER BY r.id{page}""", args
        ).fetchall()
    items = []
    for row in rows:
        place = db._result_row(row)
        item = {k: place[k] for k in row.keys() if k not in ("version", "payload")}
        for key in ("name", "industry", "address"):
            item[key] = item[key] or ""
        item["is_demo"] = int(task["mode"] == "demo" or bool(item["is_demo"]))
        item["mail"] = _read(row) if row["payload"] else None
        item["hook_url"] = hooks.hook_url(task_id, item["id"])
        items.append(item)
    return {"items": items, "total": total, "all": all_count, "limit": limit, "offset": offset}


@router.get("/tasks/{task_id}/mail/{result_id}")
def candidate_one(task_id: str, result_id: int) -> dict:
    """单条候选：打开编辑器前核对最新版本，避免为一条记录拉回整个列表。"""
    with db._db() as conn:
        conn.execute("BEGIN")
        row = conn.execute(
            f"""SELECT r.id, r.name, r.industry, r.address, r.emails, r.rating, r.reviews,
                       r.ai_opportunities, r.is_demo, m.version, m.payload
                FROM results r LEFT JOIN mail_versions m ON m.result_id=r.id AND m.current=1
                WHERE r.task_id=? AND r.id=?""", (task_id, result_id)
        ).fetchone()
        if not row:
            raise HTTPException(404, "任务中不存在指定企业")
        mode = conn.execute("SELECT mode FROM tasks WHERE id=?", (task_id,)).fetchone()["mode"]
    place = db._result_row(row)
    item = {k: place[k] for k in row.keys() if k not in ("version", "payload")}
    for key in ("name", "industry", "address"):
        item[key] = item[key] or ""
    item["is_demo"] = int(mode == "demo" or bool(item["is_demo"]))
    item["mail"] = _read(row) if row["payload"] else None
    item["hook_url"] = hooks.hook_url(task_id, item["id"])
    return item


_SELECT = """SELECT r.*, m.version, m.payload FROM results r
             JOIN tasks t ON t.id=r.task_id
             LEFT JOIN mail_versions m ON m.result_id=r.id AND m.current=1
             WHERE r.task_id=? AND r.id=?"""


# ------------------------------------------------------------------ 可复用业务核心（手动与自动发共用）

def _row(conn, task_id: str, result_id: int):
    return conn.execute(_SELECT, (task_id, result_id)).fetchone()


def ensure_draft(conn, task_id: str, result_id: int) -> dict:
    """取得当前稿件；不存在则按本地规则生成并落 v1，不覆盖已有内容。调用方负责事务。"""
    row = _row(conn, task_id, result_id)
    if not row:
        raise MailFlowError(404, "任务中不存在指定企业")
    if row["payload"]:
        return _read(row)
    place = _place(row)
    mail = _draft(place, mail_content.generate(place, hooks.hook_url(task_id, result_id)), 1)
    _write(conn, mail)
    return mail


def approve_current(conn, task_id: str, result_id: int, *, version: int | None = None,
                    auto: bool = False) -> dict:
    """批准当前版本；自动发仅在规则预评达标后调用。调用方负责事务。"""
    row = _row(conn, task_id, result_id)
    if not row or not row["payload"]:
        raise MailFlowError(404, "任务中不存在指定邮件")
    old = _read(row)
    if version is not None and old["version"] != version:
        raise MailFlowError(409, "邮件已更新，请刷新后再操作")
    if old["status"] == "approved":
        return old
    _validate_approval(old)
    mail = dict(old, version=old["version"] + 1, status="approved")
    if auto:
        mail["auto_approved"] = True
    conn.execute(
        "DELETE FROM mail_versions WHERE result_id=? AND version=? AND current=1",
        (result_id, old["version"]),
    )
    _write(conn, mail)
    return mail


_SEND_LOCKS: dict[tuple[str, int], threading.RLock] = {}
_SEND_LOCKS_GUARD = threading.Lock()


def result_lock(task_id: str, result_id: int) -> threading.RLock:
    """同一封邮件的进程内互斥锁：手动发送、自动发与编辑共用，避免并发发送/发送中被改。"""
    with _SEND_LOCKS_GUARD:
        return _SEND_LOCKS.setdefault((task_id, int(result_id)), threading.RLock())


def _load_approved(conn, task_id: str, result_id: int, *,
                   version: int | None = None) -> dict:
    """只读校验当前版本可发送，返回邮件快照；不写库。"""
    row = _row(conn, task_id, result_id)
    if not row or not row["payload"]:
        raise MailFlowError(404, "任务中不存在指定邮件")
    task = conn.execute("SELECT mode FROM tasks WHERE id=?", (task_id,)).fetchone()
    old = _read(row)
    if version is not None and old["version"] != version:
        raise MailFlowError(409, "邮件已更新，请刷新后再发送")
    if old["status"] != "approved":
        raise MailFlowError(400, "仅已批准的邮件可以发送，请先审核并批准当前版本。")
    place = _place(row)
    if (task and task["mode"] == "demo") or place.get("is_demo"):
        raise MailFlowError(400, "演示数据禁止外发。")
    _validate_approval(old)
    return old


def _accepts_transcript(target) -> bool:
    """发信函数是否支持第三个参数（会话记录）；兼容旧的两参数实现与测试替身。"""
    try:
        parameters = inspect.signature(target).parameters
    except (TypeError, ValueError):
        return False
    if "transcript" in parameters:
        return True
    return len(parameters) >= 3


def deliver_mail(task_id: str, result_id: int, account: dict, *,
                 version: int | None = None, auto: bool = False,
                 sender: Callable[[dict, dict], None] | None = None) -> dict:
    """发送已批准邮件：只读校验 → SMTP 发送 → 短写事务记录新版本。

    SMTP 网络等待期间不占用 SQLite 写事务，避免其它写操作 ``database is locked``；
    同一封邮件由 result_lock 串行化，发送期间禁止编辑该邮件。
    SMTP 超时上限 30 秒；发送失败抛 MailFlowError(502) 且不写版本。
    发送过程（SMTP 命令与服务器回应）会写入任务日志，便于排查失败原因。
    """
    with result_lock(task_id, result_id):
        with db._db() as conn:
            old = _load_approved(conn, task_id, result_id, version=version)
        prefix = "自动发" if auto else ""
        recipient = str(old.get("recipient") or "").strip()
        transcript = mail_accounts.Transcript()
        db.add_log(task_id, f"{prefix}发送邮件：{recipient} ← {account.get('email')}"
                            f"（版本 v{old.get('version')}）")
        try:
            target = sender or mail_accounts.send_message
            if _accepts_transcript(target):
                target(account, old, transcript)
            else:
                target(account, old)
        except mail_accounts.MailSendError as error:
            session = transcript.text()
            db.add_log(task_id, f"{prefix}发送失败：{recipient} —— {error}", "error")
            if session:
                db.add_log(task_id, f"SMTP 会话：\n{session}", "error")
            detail = str(error) + (f"\n\nSMTP 会话：\n{session}" if session else "")
            raise MailFlowError(502, detail) from None
        note = f"{prefix}由 {account.get('email')} 发送"
        if old.get("note"):
            note = f"{old['note']}；{note}"
        mail = dict(old, version=old["version"] + 1, note=note,
                    sent_from=account.get("email", ""), sent_at=db.now_iso())
        if mail.get("feedback", "none") == "none":
            mail["feedback"] = "sent"
        if auto:
            mail["auto_sent"] = True
        with db._db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = _row(conn, task_id, result_id)
            if not row or not row["payload"]:
                raise MailFlowError(404, "邮件已发出，但任务或邮件记录已不存在。")
            current = _read(row)
            if current["version"] != old["version"]:
                raise MailFlowError(409, "邮件在发送期间已被修改，请刷新后核对发送结果。")
            conn.execute(
                "DELETE FROM mail_versions WHERE result_id=? AND version=? AND current=1",
                (result_id, old["version"]),
            )
            _write(conn, mail)
        session = transcript.text()
        db.add_log(task_id, f"{prefix}发送成功：{recipient}（{mail.get('sent_at')}）")
        if session:
            db.add_log(task_id, f"SMTP 会话：\n{session}")
        # 会话记录只随响应返回，不写进邮件版本（避免污染持久化的 payload）。
        return dict(mail, send_log=session)


@router.post("/tasks/{task_id}/mail")
def generate_batch(task_id: str, body: Batch) -> dict:
    items = []
    with db._db() as conn:
        # Reserve the writer before checking existence; a mixed batch rolls back as one.
        conn.execute("BEGIN IMMEDIATE")
        for result_id in dict.fromkeys(body.result_ids):
            row = conn.execute(_SELECT, (task_id, result_id)).fetchone()
            if not row:
                raise HTTPException(404, "任务中不存在指定企业")
            if row["payload"]:
                items.append(_read(row))
            else:
                place = _place(row)
                mail = _draft(place, mail_content.generate(
                    place, hooks.hook_url(task_id, result_id)), 1)
                _write(conn, mail)
                items.append(mail)
    return {"items": items}


@router.post("/tasks/{task_id}/mail/{result_id}")
def change_mail(task_id: str, result_id: Annotated[int, Path(gt=0, le=MAX_ID)],
                body: Annotated[Edit | Review | Feedback, Body(discriminator="action")]) -> dict:
    lock = result_lock(task_id, result_id)
    if not lock.acquire(blocking=False):
        raise HTTPException(409, "邮件正在发送，请稍候再试")
    try:
        with db._db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(_SELECT, (task_id, result_id)).fetchone()
            if not row or not row["payload"]:
                raise HTTPException(404, "任务中不存在指定邮件")
            old = _read(row)
            if old["version"] != body.version:
                raise HTTPException(409, "邮件已更新，请刷新后再操作")
            mail = dict(old, version=body.version + 1)
            archive = False
            if body.action in ("edit", "optimize"):
                place = _place(row)
                fields = (body.model_dump() if body.action == "edit"
                          else mail_content.optimize(place, {key: old[key] for key in EDIT_FIELDS},
                                                     hooks.hook_url(task_id, result_id)))
                mail = _draft(place, fields, mail["version"])
                archive = old["status"] == "approved" and (old["feedback"] != "none" or bool(old["note"]))
            elif body.action == "approve":
                _validate_approval(mail)
                mail["status"] = "approved"
            else:
                if old["status"] != "approved":
                    raise HTTPException(400, "仅已批准邮件可以登记反馈")
                mail.update(feedback=body.feedback, note=body.note)
                # Keep the original assessment even if enrichment has since changed the place.
                previous = mail_content.feedback_suggestions(old["feedback"])
                original = [tip for tip in old["suggestions"] if tip not in previous]
                mail["suggestions"] = mail_content.feedback_suggestions(body.feedback) + original
            where = " WHERE result_id=? AND version=? AND current=1"
            statement = "UPDATE mail_versions SET current=0" if archive else "DELETE FROM mail_versions"
            conn.execute(statement + where, (result_id, body.version))
            _write(conn, mail)
        return mail
    finally:
        lock.release()


@router.get("/mail/library")
def library() -> dict:
    with db._db() as conn:
        rows = conn.execute(
            """SELECT r.id, r.name, r.industry, m.version, m.payload
               FROM mail_versions m JOIN results r ON r.id=m.result_id
               JOIN tasks t ON t.id=r.task_id
               WHERE t.mode='live' AND r.is_demo=0 ORDER BY r.id DESC, m.version DESC"""
        ).fetchall()
    items = []
    for row in rows:
        mail = _read(row)
        if mail["status"] == "approved" and mail["feedback"] != "negative" and (
            mail["feedback"] in ("meeting", "positive") or mail["score"] >= 85
        ):
            items.append(dict(mail, name=row["name"] or "", industry=row["industry"] or ""))
    items.sort(key=lambda m: (m["feedback"] in ("meeting", "positive"), m["score"]), reverse=True)
    return {"items": items}


# ------------------------------------------------------------------ 发件邮箱账号

@router.get("/mail/accounts")
def list_accounts() -> dict:
    """已配置的邮箱账号列表（不含密码，仅打码结果）。"""
    return {"items": mail_accounts.public_accounts()}


@router.put("/mail/accounts")
def put_accounts(body: MailAccountList) -> dict:
    """整体保存邮箱账号；password 留空表示沿用已保存的密码。"""
    try:
        mail_accounts.save_accounts([item.model_dump() for item in body.accounts])
    except ValueError as error:
        raise HTTPException(400, str(error)) from None
    return {"items": mail_accounts.public_accounts()}


@router.post("/mail/accounts/test")
async def test_account(body: MailAccountTest) -> dict:
    """测试 SMTP 连接与认证，不发送邮件、不落盘。

    连不通时自动在同一主机上诊断常见端口/协议组合，区分"网络不通"与
    "端口协议不匹配"，并给出可直接套用的组合建议。
    """
    try:
        account = mail_accounts.resolve(body.account.model_dump())
    except ValueError as error:
        raise HTTPException(400, str(error)) from None
    started = time.perf_counter()
    ok, message = await asyncio.to_thread(mail_accounts.test_connection, account)
    diagnosis = None
    advice = None
    if not ok:
        diagnosis = await asyncio.to_thread(mail_accounts.diagnose_account, account)
        advice = diagnosis.get("advice")
        summary = "，".join(
            f"{mail_accounts.PROTOCOLS.get(item['protocol'], item['protocol'])}·{item['port']}"
            f" {'可连接' if item['ok'] else '不通'}"
            for item in diagnosis["results"]
        )
        message = f"{message}。诊断 {diagnosis['host']}：{summary}"
        if advice:
            message += f"。建议改用 {advice['label']}"
    latency_ms = int((time.perf_counter() - started) * 1000)
    return {"ok": bool(ok), "message": message, "latency_ms": latency_ms,
            "diagnosis": diagnosis, "advice": advice}


# ------------------------------------------------------------------ OAuth2 授权（设备码流程）

def _oauth_account(account_id: str) -> dict:
    account = mail_accounts.find(account_id)
    if not account:
        raise HTTPException(404, "发件账号不存在，请先保存账号。")
    if account.get("auth") != "oauth":
        raise HTTPException(400, "该账号未选择 OAuth2 认证方式。")
    return account


@router.post("/mail/accounts/{account_id}/oauth/start")
def oauth_start(account_id: str) -> dict:
    """向微软申请设备码：返回验证码与授权地址，供设置界面展示给用户。"""
    account = _oauth_account(account_id)
    try:
        return mail_oauth.start_device_flow(account)
    except mail_oauth.OAuthError as error:
        raise HTTPException(502, str(error)) from None


@router.post("/mail/accounts/{account_id}/oauth/poll")
def oauth_poll(account_id: str) -> dict:
    """轮询一次授权结果；成功后保存 refresh_token，账号状态变为已授权。"""
    _oauth_account(account_id)
    return mail_oauth.poll_device_flow(account_id)


@router.delete("/mail/accounts/{account_id}/oauth")
def oauth_revoke(account_id: str) -> dict:
    """清除本地保存的 OAuth2 令牌（取消授权）。"""
    if not mail_accounts.find(account_id):
        raise HTTPException(404, "发件账号不存在。")
    mail_oauth.clear_token(account_id)
    return {"ok": True}


# ------------------------------------------------------------------ 发送

@router.post("/tasks/{task_id}/mail/{result_id}/send")
async def send_mail(task_id: str, result_id: Annotated[int, Path(gt=0, le=MAX_ID)],
                    body: SendMail) -> dict:
    """用选定的发件账号发送已批准的正式邮件；演示数据禁止外发。"""
    account = mail_accounts.find(body.account_id)
    if not account:
        raise HTTPException(404, "发件账号不存在，请在设置中添加邮箱账号。")
    # SMTP 在 worker 线程中执行；发送等待期间不持有 SQLite 写事务，避免其它请求 database is locked。
    return await asyncio.to_thread(
        deliver_mail, task_id, result_id, account, version=body.version, auto=False)
