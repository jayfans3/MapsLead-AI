"""按行业定时自动发送已达标邮件草稿，并汇总行业指标 Grid。

核心工程能力全部在本模块与 mail.deliver_mail 中，不依赖 FastAPI 或前端；
HTTP 路由在文件末尾，仅做参数校验与转发。自动发默认只处理真实（非演示）
企业，且只在规则预评达到行业门槛时自动批准并发送。
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Callable

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field
from typing import Literal

from . import db, mail, mail_accounts

logger = logging.getLogger("mapslead.auto_send")

TICK_SECONDS = 15
MIN_INTERVAL_MINUTES = 1
MAX_INTERVAL_MINUTES = 10080  # 7 天
MAX_BATCH = 10
MIN_MIN_SCORE = 0
MAX_MIN_SCORE = 100
_TIME = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


class RuleIn(BaseModel, extra="forbid"):
    industry: str = Field(min_length=1, max_length=80)
    schedule_type: Literal["interval", "daily"] = "interval"
    interval_minutes: int = Field(60, ge=MIN_INTERVAL_MINUTES, le=MAX_INTERVAL_MINUTES)
    run_time: str = "09:00"
    min_score: int = Field(80, ge=MIN_MIN_SCORE, le=MAX_MIN_SCORE)
    batch_size: int = Field(1, ge=1, le=MAX_BATCH)
    account_id: str = Field("", max_length=64)
    status: Literal["active", "paused"] | None = None


class RunIn(BaseModel, extra="forbid"):
    dry_run: bool = True


# ------------------------------------------------------------------ 时间与校验

def now_dt() -> datetime:
    return datetime.now(timezone.utc)


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def normalize_rule(data: dict, existing: dict | None = None) -> dict:
    """校验并归一化行业规则；非法值抛 ValueError。"""
    data = dict(data or {})
    industry = " ".join(str(data.get("industry") or (existing or {}).get("industry") or "").split())
    if not industry or len(industry) > 80:
        raise ValueError("请填写 1–80 字的行业名称。")
    schedule_type = str(data.get("schedule_type") or (existing or {}).get("schedule_type") or "interval")
    if schedule_type not in ("interval", "daily"):
        raise ValueError("定时方式仅支持 interval（间隔）或 daily（每天定时）。")
    raw_interval = data.get("interval_minutes", (existing or {}).get("interval_minutes", 60))
    try:
        interval_minutes = int(raw_interval)
    except (TypeError, ValueError):
        raise ValueError("间隔分钟数必须为整数。") from None
    if not MIN_INTERVAL_MINUTES <= interval_minutes <= MAX_INTERVAL_MINUTES:
        raise ValueError(f"间隔需在 {MIN_INTERVAL_MINUTES}–{MAX_INTERVAL_MINUTES} 分钟之间。")
    run_time = str(data.get("run_time") or (existing or {}).get("run_time") or "09:00").strip()
    if not _TIME.fullmatch(run_time):
        raise ValueError("每日定时需为 HH:MM（24 小时制）。")
    raw_score = data.get("min_score", (existing or {}).get("min_score", 80))
    raw_batch = data.get("batch_size", (existing or {}).get("batch_size", 1))
    try:
        min_score, batch_size = int(raw_score), int(raw_batch)
    except (TypeError, ValueError):
        raise ValueError("预评门槛与每轮条数必须为整数。") from None
    if not MIN_MIN_SCORE <= min_score <= MAX_MIN_SCORE:
        raise ValueError("预评门槛需在 0–100 之间。")
    if not 1 <= batch_size <= MAX_BATCH:
        raise ValueError(f"每轮发送条数需在 1–{MAX_BATCH} 之间。")
    account_id = str(data.get("account_id", (existing or {}).get("account_id", "")) or "").strip()
    if account_id and not mail_accounts.find(account_id):
        raise ValueError("所选发件账号不存在，请先在设置中配置。")
    status = data.get("status") or (existing or {}).get("status") or "active"
    if status not in ("active", "paused"):
        raise ValueError("状态仅支持 active 或 paused。")
    return {
        "industry": industry,
        "schedule_type": schedule_type,
        "interval_minutes": interval_minutes,
        "run_time": run_time,
        "min_score": min_score,
        "batch_size": batch_size,
        "account_id": account_id,
        "status": status,
    }


def compute_next_run(rule: dict, now: datetime | None = None) -> str:
    """计算下一次运行时间（UTC ISO）。daily 表示本地时区每日 HH:MM。"""
    now = now or now_dt()
    if rule.get("schedule_type") == "daily":
        hh, mm = (int(p) for p in str(rule.get("run_time") or "09:00").split(":"))
        local = now.astimezone()
        target = local.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if target <= local:
            target += timedelta(days=1)
        return target.astimezone(timezone.utc).isoformat(timespec="seconds")
    minutes = int(rule.get("interval_minutes") or 60)
    return (now + timedelta(minutes=minutes)).isoformat(timespec="seconds")


# ------------------------------------------------------------------ 查询与指标

_RULE_SELECT = "SELECT * FROM auto_send_rules"


def _row_to_rule(row) -> dict:
    return dict(row)


def _metrics(conn) -> dict[int, dict]:
    """以 auto_send_logs 为单一事实源计算每个行业的发送指标。"""
    rows = conn.execute(
        """SELECT rule_id,
                  COUNT(*) AS sent_count,
                  AVG(score) AS avg_score,
                  MAX(ts) AS last_sent_at
           FROM auto_send_logs WHERE status='sent' GROUP BY rule_id"""
    ).fetchall()
    return {
        int(r["rule_id"]): {
            "sent_count": int(r["sent_count"]),
            "avg_score": round(float(r["avg_score"]), 1) if r["avg_score"] is not None else None,
            "last_sent_at": r["last_sent_at"],
        }
        for r in rows
    }


def _pending_counts(conn) -> dict[str, int]:
    """各行业待发候选数（真实企业、有邮箱、未发送且未负反馈）。"""
    rows = conn.execute(
        """SELECT TRIM(COALESCE(r.industry,'')) AS industry, COUNT(*) AS total
           FROM results r
           JOIN tasks t ON t.id=r.task_id
           LEFT JOIN mail_versions m ON m.result_id=r.id AND m.current=1
           WHERE t.mode='live' AND COALESCE(r.is_demo,0)=0
             AND r.emails NOT IN ('', '[]', 'null')
             AND (m.payload IS NULL OR (
                  json_extract(m.payload, '$.feedback') NOT IN ('sent', 'negative')
                  AND COALESCE(json_extract(m.payload, '$.sent_at'), '') = ''))
           GROUP BY industry COLLATE NOCASE"""
    ).fetchall()
    return {str(r["industry"]): int(r["total"]) for r in rows if r["industry"]}


def _public_rule(row: dict, metric: dict | None = None, pending: int = 0,
                 account_email: str = "", default_email: str = "") -> dict:
    m = metric or {}
    account_email = account_email or default_email
    return {
        "id": int(row["id"]),
        "industry": row["industry"],
        "schedule_type": row["schedule_type"],
        "interval_minutes": int(row["interval_minutes"]),
        "run_time": row["run_time"],
        "min_score": int(row["min_score"]),
        "batch_size": int(row["batch_size"]),
        "account_id": row["account_id"] or "",
        "account_email": account_email,
        "status": row["status"],
        "next_run_at": row["next_run_at"],
        "last_run_at": row["last_run_at"],
        "last_error": row["last_error"] or "",
        "created_at": row["created_at"],
        "avg_score": m.get("avg_score"),
        "sent_count": m.get("sent_count", 0),
        "last_sent_at": m.get("last_sent_at"),
        "pending_count": pending,
    }


def _account_map() -> dict[str, str]:
    return {a["id"]: a["email"] for a in mail_accounts.public_accounts()}


def _default_email() -> str:
    return next((a["email"] for a in mail_accounts.public_accounts() if a.get("is_default")), "")


def get_rule(rule_id: int) -> dict | None:
    with db._db() as conn:
        row = conn.execute("SELECT * FROM auto_send_rules WHERE id=?", (rule_id,)).fetchone()
        if not row:
            return None
        metric = _metrics(conn).get(rule_id)
        pending = _pending_counts(conn).get(row["industry"], 0)
    return _public_rule(_row_to_rule(row), metric, pending,
                        _account_map().get(row["account_id"] or "", ""), _default_email())


def list_rules() -> dict:
    """返回行业 Grid 全部格子、可用行业建议与发件账号摘要。"""
    with db._db() as conn:
        rows = conn.execute("SELECT * FROM auto_send_rules ORDER BY id").fetchall()
        metrics = _metrics(conn)
        pending = _pending_counts(conn)
        industries = [r[0] for r in conn.execute(
            """SELECT DISTINCT TRIM(COALESCE(industry,'')) FROM results
               WHERE TRIM(COALESCE(industry,'')) != '' ORDER BY 1"""
        ).fetchall()]
    accounts = _account_map()
    default_email = _default_email()
    items = [
        _public_rule(_row_to_rule(r), metrics.get(int(r["id"])),
                     pending.get(r["industry"], 0), accounts.get(r["account_id"] or "", ""), default_email)
        for r in rows
    ]
    return {
        "items": items,
        "industries": industries,
        "accounts": [
            {"id": a["id"], "name": a["name"], "email": a["email"], "is_default": a["is_default"]}
            for a in mail_accounts.public_accounts()
        ],
    }


def create_rule(data: dict) -> dict:
    rule = normalize_rule(data)
    with db._db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        exists = conn.execute(
            "SELECT id FROM auto_send_rules WHERE industry=? COLLATE NOCASE",
            (rule["industry"],),
        ).fetchone()
        if exists:
            raise ValueError(f"行业「{rule['industry']}」已有自动发格子，请直接修改间隔或状态。")
        next_at = compute_next_run(rule) if rule["status"] == "active" else None
        conn.execute(
            """INSERT INTO auto_send_rules
               (industry, schedule_type, interval_minutes, run_time, min_score, batch_size,
                account_id, status, next_run_at, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (rule["industry"], rule["schedule_type"], rule["interval_minutes"], rule["run_time"],
             rule["min_score"], rule["batch_size"], rule["account_id"], rule["status"],
             next_at, db.now_iso()),
        )
        rule_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    result = get_rule(int(rule_id))
    assert result is not None
    return result


def update_rule(rule_id: int, data: dict) -> dict | None:
    with db._db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM auto_send_rules WHERE id=?", (rule_id,)).fetchone()
        if not row:
            return None
        rule = normalize_rule(data, _row_to_rule(row))
        next_at = row["next_run_at"]
        if rule["status"] == "paused":
            next_at = None
        elif not next_at or row["status"] == "paused" or row["schedule_type"] != rule["schedule_type"] \
                or row["interval_minutes"] != rule["interval_minutes"] or row["run_time"] != rule["run_time"]:
            next_at = compute_next_run(rule)
        conn.execute(
            """UPDATE auto_send_rules SET industry=?, schedule_type=?, interval_minutes=?, run_time=?,
               min_score=?, batch_size=?, account_id=?, status=?, next_run_at=? WHERE id=?""",
            (rule["industry"], rule["schedule_type"], rule["interval_minutes"], rule["run_time"],
             rule["min_score"], rule["batch_size"], rule["account_id"], rule["status"], next_at, rule_id),
        )
    return get_rule(rule_id)


def set_status(rule_id: int, status: str) -> dict | None:
    return update_rule(rule_id, {"status": status})


def delete_rule(rule_id: int) -> bool:
    with db._db() as conn:
        cur = conn.execute("DELETE FROM auto_send_rules WHERE id=?", (rule_id,))
        return cur.rowcount > 0


def get_logs(rule_id: int, limit: int = 50) -> list[dict] | None:
    with db._db() as conn:
        if not conn.execute("SELECT 1 FROM auto_send_rules WHERE id=?", (rule_id,)).fetchone():
            return None
        rows = conn.execute(
            """SELECT id, result_id, task_id, company, industry, recipient, score, status,
                      message, sent_from, ts
               FROM auto_send_logs WHERE rule_id=? ORDER BY id DESC LIMIT ?""",
            (rule_id, limit),
        ).fetchall()
    return [dict(r) for r in reversed(rows)]


# ------------------------------------------------------------------ 执行引擎

_CANDIDATES = """SELECT r.id, r.task_id, r.name, r.emails, r.is_demo, t.mode AS task_mode,
                       m.version, m.payload
                FROM results r
                JOIN tasks t ON t.id = r.task_id
                LEFT JOIN mail_versions m ON m.result_id=r.id AND m.current=1
                WHERE TRIM(COALESCE(r.industry,'')) = ? COLLATE NOCASE
                  AND t.mode='live' AND COALESCE(r.is_demo,0)=0
                  AND r.emails NOT IN ('', '[]', 'null')
                ORDER BY r.id"""
_ONE_CANDIDATE = """SELECT r.id, r.task_id, r.name, r.emails, r.is_demo, t.mode AS task_mode,
                           m.version, m.payload
                    FROM results r JOIN tasks t ON t.id=r.task_id
                    LEFT JOIN mail_versions m ON m.result_id=r.id AND m.current=1
                    WHERE r.id=?"""


def _eligible(row) -> bool:
    """已发送、负反馈（退订/拒绝）的线索不再自动跟进。"""
    if row["task_mode"] != "live" or row["is_demo"]:
        return False
    if not row["payload"]:
        return True
    try:
        payload = dict(json.loads(row["payload"]))
    except ValueError:
        return True
    return payload.get("feedback") not in ("sent", "negative") and not payload.get("sent_at")


def _log(conn, rule_id: int, row, score: int | None, status: str,
         message: str, sent_from: str = "", recipient: str = "") -> None:
    conn.execute(
        """INSERT INTO auto_send_logs
           (rule_id, result_id, task_id, company, industry, recipient, score, status, message, sent_from, ts)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (rule_id, row["id"] if row else None, row["task_id"] if row else "",
         row["name"] if row else "", row.get("industry", "") if row else "",
         recipient or (row.get("recipient", "") if row else ""),
         score, status, message[:500], sent_from, db.now_iso()),
    )


def _resolve_account(rule: dict) -> dict | None:
    accounts = mail_accounts.load_accounts()
    if rule.get("account_id"):
        return next((a for a in accounts if a.get("id") == rule["account_id"]), None)
    return next((a for a in accounts if a.get("is_default")), accounts[0] if accounts else None)


def run_rule(rule_id: int, *, dry_run: bool = False,
             sender: Callable[[dict, dict], None] | None = None) -> dict:
    """执行一个行业格子的自动发。dry_run 只返回预演清单、不发送也不写日志。"""
    with db._db() as conn:
        row = conn.execute("SELECT * FROM auto_send_rules WHERE id=?", (rule_id,)).fetchone()
        if not row:
            raise KeyError("自动发格子不存在")
        rule = _row_to_rule(row)
    account = _resolve_account(rule)
    candidates = []
    with db._db() as conn:
        rows = conn.execute(_CANDIDATES, (rule["industry"],)).fetchall()
        candidates = [dict(r) for r in rows if _eligible(r)]

    summary = {"rule_id": rule_id, "industry": rule["industry"], "dry_run": bool(dry_run),
               "sent": 0, "skipped": 0, "errors": 0, "items": []}
    if not account:
        message = "尚未配置发件邮箱账号，请在设置中添加邮箱账号。"
        summary["errors"] = 1
        summary["items"].append({"status": "error", "message": message})
        if dry_run:
            return summary
        with db._db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            _log(conn, rule_id, None, None, "error", message)
            conn.execute("UPDATE auto_send_rules SET last_run_at=?, last_error=?, next_run_at=? WHERE id=?",
                         (db.now_iso(), message, compute_next_run(rule), rule_id))
        summary["rule"] = get_rule(rule_id)
        return summary

    last_error = ""
    for cand in candidates:
        if summary["sent"] >= int(rule["batch_size"]):
            break
        try:
            if dry_run:
                # 试跑不发信，只在短事务里生成/批准草稿并返回预演清单
                with db._db() as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    current = conn.execute(_ONE_CANDIDATE, (cand["id"],)).fetchone()
                    if not current or not _eligible(current):
                        continue
                    current = dict(current)
                    draft = mail.ensure_draft(conn, current["task_id"], current["id"])
                    score = int(draft.get("score") or 0)
                    if draft["status"] != "approved":
                        if score < int(rule["min_score"]):
                            summary["skipped"] += 1
                            summary["items"].append({"result_id": current["id"], "company": current["name"],
                                                     "score": score, "status": "skipped"})
                            continue
                        draft = mail.approve_current(conn, current["task_id"], current["id"], auto=True)
                summary["sent"] += 1
                summary["items"].append({"result_id": current["id"], "company": current["name"],
                                         "recipient": draft["recipient"], "score": score,
                                         "status": "would_send"})
                continue

            with mail.result_lock(cand["task_id"], cand["id"]):
                # 1) 短写事务：复核资格、生成/批准草稿；低分只记 skipped 日志
                with db._db() as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    current = conn.execute(_ONE_CANDIDATE, (cand["id"],)).fetchone()
                    if not current or not _eligible(current):
                        continue
                    current = dict(current)
                    draft = mail.ensure_draft(conn, current["task_id"], current["id"])
                    score = int(draft.get("score") or 0)
                    if draft["status"] != "approved":
                        if score < int(rule["min_score"]):
                            _log(conn, rule_id, current, score, "skipped",
                                 f"规则预评 {score} 低于门槛 {rule['min_score']}，未发送",
                                 recipient=draft["recipient"])
                            summary["skipped"] += 1
                            summary["items"].append({"result_id": current["id"], "company": current["name"],
                                                     "score": score, "status": "skipped"})
                            continue
                        mail.approve_current(conn, current["task_id"], current["id"], auto=True)
                # 2) SMTP 发送不占用数据库写锁（deliver_mail 内部只用短事务读写版本）
                sent = mail.deliver_mail(current["task_id"], current["id"], account,
                                         auto=True, sender=sender)
                # 3) 短写事务：记录发送日志
                with db._db() as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    _log(conn, rule_id, current, score, "sent",
                         f"规则预评 {score} ≥ 门槛 {rule['min_score']}，自动批准并发送",
                         account.get("email", ""), sent["recipient"])
            summary["sent"] += 1
            summary["items"].append({"result_id": current["id"], "company": current["name"],
                                     "recipient": sent["recipient"], "score": score,
                                     "status": "sent", "sent_from": account.get("email", "")})
        except mail.MailFlowError as error:
            detail = str(getattr(error, "detail", error))
            last_error = detail
            summary["errors"] += 1
            summary["items"].append({"result_id": cand["id"], "company": cand["name"],
                                     "status": "error", "message": detail})
            if not dry_run:
                with db._db() as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    _log(conn, rule_id, cand, None, "error", detail)
        except Exception as error:  # noqa: BLE001 - 单条失败不中断同批次其它企业
            detail = f"自动发异常：{error}"
            last_error = detail
            summary["errors"] += 1
            summary["items"].append({"result_id": cand["id"], "company": cand["name"],
                                     "status": "error", "message": detail})
            if not dry_run:
                with db._db() as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    _log(conn, rule_id, cand, None, "error", detail)

    if not dry_run:
        with db._db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "UPDATE auto_send_rules SET last_run_at=?, last_error=?, next_run_at=? WHERE id=?",
                (db.now_iso(), last_error, compute_next_run(rule), rule_id),
            )
    summary["rule"] = get_rule(rule_id)
    return summary


def run_due_rules(sender: Callable[[dict, dict], None] | None = None) -> list[dict]:
    """调度入口：先原子认领到期规则，再逐条执行，避免并发重复发送。"""
    now = db.now_iso()
    due: list[dict] = []
    with db._db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(
            """SELECT * FROM auto_send_rules
               WHERE status='active' AND (next_run_at IS NULL OR next_run_at <= ?)""",
            (now,),
        ).fetchall()
        for row in rows:
            rule = _row_to_rule(row)
            conn.execute("UPDATE auto_send_rules SET next_run_at=? WHERE id=?",
                         (compute_next_run(rule), rule["id"]))
            due.append(rule)
    return [run_rule(int(r["id"]), sender=sender) for r in due]


class AutoSendScheduler:
    """独立后台定时循环；只依赖 run_due_rules，可由测试直接调用。"""

    def __init__(self, tick_seconds: float = TICK_SECONDS) -> None:
        self.tick_seconds = tick_seconds
        self._task: asyncio.Task | None = None

    async def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if not self._task:
            return
        self._task.cancel()
        try:
            await self._task
        except asyncio.CancelledError:
            pass
        self._task = None

    async def _loop(self) -> None:
        while True:
            try:
                await asyncio.to_thread(run_due_rules)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - 单次失败不能杀死后台循环
                logger.exception("自动发调度执行失败")
            await asyncio.sleep(self.tick_seconds)


# ------------------------------------------------------------------ HTTP 路由（薄层）

router = APIRouter(prefix="/api/auto-send", tags=["AutoSend"])


@router.get("/rules")
def api_list_rules() -> dict:
    return list_rules()


@router.post("/rules", status_code=201)
def api_create_rule(body: RuleIn) -> dict:
    try:
        return create_rule(body.model_dump())
    except ValueError as error:
        raise HTTPException(400, str(error)) from None


@router.put("/rules/{rule_id}")
def api_update_rule(rule_id: int, body: RuleIn) -> dict:
    try:
        result = update_rule(rule_id, body.model_dump())
    except ValueError as error:
        raise HTTPException(400, str(error)) from None
    if not result:
        raise HTTPException(404, "自动发格子不存在")
    return result


@router.post("/rules/{rule_id}/pause")
def api_pause_rule(rule_id: int) -> dict:
    result = set_status(rule_id, "paused")
    if not result:
        raise HTTPException(404, "自动发格子不存在")
    return result


@router.post("/rules/{rule_id}/resume")
def api_resume_rule(rule_id: int) -> dict:
    result = set_status(rule_id, "active")
    if not result:
        raise HTTPException(404, "自动发格子不存在")
    return result


@router.delete("/rules/{rule_id}")
def api_delete_rule(rule_id: int) -> dict:
    if not delete_rule(rule_id):
        raise HTTPException(404, "自动发格子不存在")
    return {"ok": True}


@router.post("/rules/{rule_id}/run")
def api_run_rule(rule_id: int, body: RunIn | None = None) -> dict:
    try:
        return run_rule(rule_id, dry_run=bool(body.dry_run) if body else True)
    except KeyError as error:
        raise HTTPException(404, str(error)) from None


@router.get("/rules/{rule_id}/logs")
def api_rule_logs(rule_id: int, limit: int = Query(50, ge=1, le=300)) -> dict:
    items = get_logs(rule_id, limit)
    if items is None:
        raise HTTPException(404, "自动发格子不存在")
    return {"items": items}
