"""本地用量与配额（借鉴 pro-vip 的计费周期 / 用量快照 / 付费墙 / 事件流水）。

核心工程能力全部在本模块，只依赖项目自身的 SQLite（db），不依赖 service-mall、
new-api、DSH 实例或任何外部服务；HTTP 路由在文件末尾，仅做参数校验与转发。

数据事实源分工：
- 用量：直接统计 tasks / results / auto_send_logs 的真实记录，不另记账；
- 配额策略与计费窗口：quota_policy（本模块是唯一写入口）；
- 审计流水：quota_events。

计量口径：周期窗口内创建的真实（live）任务数；离线演示（demo）永久豁免。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from . import db

SUB_TYPES = ("MONTHLY", "QUARTERLY", "YEARLY")
MAX_QUOTA = 1_000_000


class QuotaError(ValueError):
    """配额策略或周期参数非法。"""


def now() -> datetime:
    """UTC 当前时间，集中在此便于测试注入。"""
    return datetime.now(timezone.utc)


def _fmt(dt: datetime) -> str:
    """与 db.now_iso() 保持一致的 UTC ISO 秒精度，保证字符串区间比较正确。"""
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def period_bounds(sub_type: str, start: date | None = None) -> tuple[datetime, datetime]:
    """当前计费周期的起止（自然月 / 季 / 年）。

    借鉴 pro-vip/vip_core.py:493 period_bounds；返回 UTC aware datetime，
    起止均精确到秒，避免手工重置后「刚才用掉的量」仍落在窗口里。
    """
    sub_type = (sub_type or "MONTHLY").upper()
    if sub_type not in SUB_TYPES:
        raise QuotaError(f"未知计费周期: {sub_type}")
    today = start or now().date()
    if sub_type == "QUARTERLY":
        month = ((today.month - 1) // 3) * 3 + 1
        start_d = date(today.year, month, 1)
        end_d = date(today.year + (1 if month > 9 else 0), 1 if month > 9 else month + 3, 1) - timedelta(days=1)
    elif sub_type == "YEARLY":
        start_d, end_d = date(today.year, 1, 1), date(today.year, 12, 31)
    else:
        start_d = date(today.year, today.month, 1)
        end_d = date(today.year + (1 if today.month == 12 else 0), 1 if today.month == 12 else today.month + 1, 1) - timedelta(days=1)
    end_time = datetime.max.time().replace(microsecond=0)
    return (
        datetime.combine(start_d, datetime.min.time(), timezone.utc),
        datetime.combine(end_d, end_time, timezone.utc),
    )


def log_event(kind: str, detail: str = "") -> None:
    """写入审计事件流水（GRANT / QUOTA_RESET / POLICY_UPDATE / PAYWALL_DENY）。"""
    with db._db() as conn:
        conn.execute(
            "INSERT INTO quota_events (kind, detail, created_at) VALUES (?, ?, ?)",
            (str(kind)[:32], str(detail)[:500], db.now_iso()),
        )


def list_events(limit: int = 100) -> list[dict[str, Any]]:
    with db._db() as conn:
        rows = conn.execute(
            "SELECT id, kind, detail, created_at FROM quota_events ORDER BY id DESC LIMIT ?",
            (max(1, min(int(limit), 500)),),
        ).fetchall()
    return [dict(r) for r in rows]


def ensure_policy() -> dict[str, Any]:
    """读取策略；首次调用初始化为「未启用 + 当前自然月窗口」。"""
    with db._db() as conn:
        row = conn.execute("SELECT * FROM quota_policy WHERE id = 1").fetchone()
        if row is None:
            p_start, p_end = period_bounds("MONTHLY")
            ts = db.now_iso()
            conn.execute(
                """INSERT OR IGNORE INTO quota_policy
                   (id, enabled, quota_total, sub_type, period_start, period_end, updated_at)
                   VALUES (1, 0, 0, 'MONTHLY', ?, ?, ?)""",
                (_fmt(p_start), _fmt(p_end), ts),
            )
            row = conn.execute("SELECT * FROM quota_policy WHERE id = 1").fetchone()
    assert row is not None
    return dict(row)


def roll_period_if_due(policy: dict[str, Any]) -> dict[str, Any]:
    """计费周期自动翻页：窗口结束后切换到当前周期（用量按窗口统计 → 额度自然重置）。"""
    if (policy.get("period_end") or "") >= db.now_iso():
        return policy
    sub_type = policy.get("sub_type") or "MONTHLY"
    p_start, p_end = period_bounds(sub_type)
    start_s, end_s = _fmt(p_start), _fmt(p_end)
    with db._db() as conn:
        conn.execute(
            "UPDATE quota_policy SET period_start = ?, period_end = ?, updated_at = ? WHERE id = 1",
            (start_s, end_s, db.now_iso()),
        )
    log_event("QUOTA_RESET", f"周期自动翻页 → {start_s} ~ {end_s}")
    return ensure_policy()


def usage_snapshot(policy: dict[str, Any]) -> dict[str, Any]:
    """周期内用量快照：全部来自真实记录，不单独记账。"""
    policy = roll_period_if_due(policy)
    start_s, end_s = policy["period_start"], policy["period_end"]
    with db._db() as conn:
        tasks = conn.execute(
            """SELECT COUNT(*) AS total,
                      SUM(CASE WHEN mode = 'live' THEN 1 ELSE 0 END) AS live,
                      SUM(CASE WHEN mode = 'demo' THEN 1 ELSE 0 END) AS demo
               FROM tasks WHERE created_at >= ? AND created_at <= ?""",
            (start_s, end_s),
        ).fetchone()
        results = conn.execute(
            """SELECT COUNT(*) AS places,
                      SUM(CASE WHEN emails NOT IN ('', '[]', 'null') THEN 1 ELSE 0 END) AS emails
               FROM results WHERE created_at >= ? AND created_at <= ?""",
            (start_s, end_s),
        ).fetchone()
        sent = conn.execute(
            "SELECT COUNT(*) FROM auto_send_logs WHERE status = 'sent' AND ts >= ? AND ts <= ?",
            (start_s, end_s),
        ).fetchone()
    total = int(policy.get("quota_total") or 0)
    enabled = bool(policy.get("enabled"))
    used = int(tasks["live"] or 0) if enabled else 0
    return {
        "quota_total": total,
        "quota_used": used,
        "quota_remain": max(total - used, 0) if (enabled and total > 0) else None,
        "tasks": int(tasks["total"] or 0),
        "live_tasks": int(tasks["live"] or 0),
        "demo_tasks": int(tasks["demo"] or 0),
        "places": int(results["places"] or 0),
        "emails": int(results["emails"] or 0),
        "sent": int(sent[0] or 0),
        "period_start": start_s,
        "period_end": end_s,
    }


def paywall(*, demo: bool = False) -> dict[str, Any]:
    """付费墙闸门：判断能否创建真实采集任务；离线演示永久豁免。"""
    if demo:
        return {"allowed": True, "reason": "DEMO_EXEMPT", "detail": "离线演示不受配额限制"}
    policy = roll_period_if_due(ensure_policy())
    if not policy.get("enabled") or int(policy.get("quota_total") or 0) <= 0:
        return {"allowed": True, "reason": "DISABLED", "detail": "未启用任务配额"}
    snapshot = usage_snapshot(policy)
    if snapshot["quota_remain"] is not None and snapshot["quota_remain"] <= 0:
        detail = (
            f"本计费周期任务额度已用完（{snapshot['quota_used']}/{snapshot['quota_total']}），"
            "可在「用量与配额」中重置或调整额度"
        )
        log_event("PAYWALL_DENY", detail)
        return {"allowed": False, "reason": "QUOTA_EXHAUSTED", "detail": detail, "usage": snapshot}
    return {"allowed": True, "reason": "OK", "detail": "额度充足", "usage": snapshot}


def update_policy(
    *, enabled: bool | None = None, quota_total: int | None = None,
    sub_type: str | None = None,
) -> dict[str, Any]:
    """更新配额策略；切换周期类型时同步重算当前窗口。"""
    policy = roll_period_if_due(ensure_policy())
    new_enabled = bool(policy["enabled"]) if enabled is None else bool(enabled)
    new_total = int(policy["quota_total"]) if quota_total is None else int(quota_total)
    if not 0 <= new_total <= MAX_QUOTA:
        raise QuotaError(f"quota_total 必须在 0 与 {MAX_QUOTA} 之间")
    new_sub = (sub_type or policy["sub_type"] or "MONTHLY").upper()
    if new_sub not in SUB_TYPES:
        raise QuotaError(f"未知计费周期: {new_sub}")

    p_start, p_end = period_bounds(new_sub)
    start_s, end_s = _fmt(p_start), _fmt(p_end)
    with db._db() as conn:
        conn.execute(
            """UPDATE quota_policy
               SET enabled = ?, quota_total = ?, sub_type = ?, period_start = ?, period_end = ?, updated_at = ?
               WHERE id = 1""",
            (int(new_enabled), new_total, new_sub, start_s, end_s, db.now_iso()),
        )
    log_event(
        "POLICY_UPDATE",
        f"enabled={int(new_enabled)} quota_total={new_total} sub_type={new_sub}",
    )
    return ensure_policy()


def reset_quota() -> dict[str, Any]:
    """手工重置周期额度：重开一个窗口（从现在到下一个自然边界），历史用量立即不计入。

    借鉴 pro-vip/vip_core.py:719 reset_quota：不能只把窗口设回当前自然周期，
    否则「今天用超的额度」重置后仍算在新窗口里，等于没重置。
    """
    policy = ensure_policy()
    sub_type = policy.get("sub_type") or "MONTHLY"
    # 从下一秒整点起算：db.now_iso() 为秒精度，同秒已创建的用量不应落进新窗口
    p_start = now().replace(microsecond=0) + timedelta(seconds=1)
    _, cur_end = period_bounds(sub_type, start=p_start.date())
    _, p_end = period_bounds(sub_type, start=cur_end.date() + timedelta(days=1))
    start_s, end_s = _fmt(p_start), _fmt(p_end)
    with db._db() as conn:
        conn.execute(
            "UPDATE quota_policy SET period_start = ?, period_end = ?, updated_at = ? WHERE id = 1",
            (start_s, end_s, db.now_iso()),
        )
    log_event("QUOTA_RESET", f"手工重置 → {start_s} ~ {end_s}")
    return usage_snapshot(ensure_policy())


def overview_stats() -> dict[str, Any]:
    """全量概览统计（不受周期窗口限制），对应管理台概览卡片。"""
    with db._db() as conn:
        tasks = conn.execute(
            """SELECT COUNT(*) AS total,
                      SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END) AS completed,
                      SUM(CASE WHEN status = 'running' THEN 1 ELSE 0 END) AS running,
                      SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failed,
                      SUM(CASE WHEN status = 'cancelled' THEN 1 ELSE 0 END) AS cancelled,
                      SUM(CASE WHEN mode = 'demo' THEN 1 ELSE 0 END) AS demo,
                      SUM(CASE WHEN mode = 'live' THEN 1 ELSE 0 END) AS live
               FROM tasks"""
        ).fetchone()
        results = conn.execute(
            """SELECT COUNT(*) AS places,
                      SUM(CASE WHEN emails NOT IN ('', '[]', 'null') THEN 1 ELSE 0 END) AS emails
               FROM results"""
        ).fetchone()
        sent = conn.execute("SELECT COUNT(*) FROM auto_send_logs WHERE status = 'sent'").fetchone()[0]
        rules = conn.execute("SELECT COUNT(*) FROM auto_send_rules WHERE status = 'active'").fetchone()[0]
    return {
        "tasks_total": int(tasks["total"] or 0),
        "tasks_completed": int(tasks["completed"] or 0),
        "tasks_running": int(tasks["running"] or 0),
        "tasks_failed": int(tasks["failed"] or 0),
        "tasks_cancelled": int(tasks["cancelled"] or 0),
        "demo_tasks": int(tasks["demo"] or 0),
        "live_tasks": int(tasks["live"] or 0),
        "places_total": int(results["places"] or 0),
        "emails_total": int(results["emails"] or 0),
        "sent_total": int(sent or 0),
        "rules_active": int(rules or 0),
    }


def payload(events_limit: int = 100) -> dict[str, Any]:
    """前端统一读取的结构化 JSON。"""
    policy = roll_period_if_due(ensure_policy())
    return {
        "policy": {
            "enabled": bool(policy["enabled"]),
            "quota_total": int(policy["quota_total"]),
            "sub_type": policy["sub_type"],
            "period_start": policy["period_start"],
            "period_end": policy["period_end"],
            "updated_at": policy["updated_at"],
        },
        "usage": usage_snapshot(policy),
        "stats": overview_stats(),
        "paywall": paywall(demo=False),
        "events": list_events(events_limit),
    }


# ---------------------------------------------------------------- HTTP API

class PolicyIn(BaseModel, extra="forbid"):
    enabled: bool | None = None
    quota_total: int | None = Field(default=None, ge=0, le=MAX_QUOTA)
    sub_type: Literal["MONTHLY", "QUARTERLY", "YEARLY"] | None = None


router = APIRouter(prefix="/api", tags=["Quota"])


@router.get("/quota", summary="概览统计、周期用量与配额状态")
def api_get_quota(limit: int = Query(100, ge=1, le=500)) -> dict[str, Any]:
    return payload(limit)


@router.get("/quota/events", summary="配额审计事件流水")
def api_quota_events(limit: int = Query(100, ge=1, le=500)) -> dict[str, Any]:
    return {"items": list_events(limit)}


@router.put("/quota/policy", summary="更新任务配额策略")
def api_put_quota_policy(body: PolicyIn) -> dict[str, Any]:
    try:
        update_policy(enabled=body.enabled, quota_total=body.quota_total, sub_type=body.sub_type)
    except QuotaError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return payload()


@router.post("/quota/reset", summary="手工重置周期额度（重开计费窗口）")
def api_reset_quota() -> dict[str, Any]:
    reset_quota()
    return payload()
