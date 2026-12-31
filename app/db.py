"""SQLite persistence for tasks, results and logs. One short-lived connection per call."""
from __future__ import annotations

import json
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator

from .config import DATA_DIR, DB_PATH

TASK_FIELDS = {
    "title", "mode", "status", "params", "progress", "message", "error",
    "total_queries", "done_queries", "places_found", "enriched_count",
    "ai_done_count", "created_at", "started_at", "finished_at", "owner_id",
}

RESULT_FIELDS = {
    "place_key", "name", "category", "industry", "description", "positioning",
    "ai_opportunities", "phone", "website", "emails", "facebook", "instagram",
    "linkedin", "twitter", "youtube", "tiktok", "address", "rating", "reviews",
    "price", "hours", "latitude", "longitude", "plus_code", "maps_url",
    "source_query", "is_demo", "analyzed_by", "extra", "created_at",
}

JSON_RESULT_FIELDS = {"ai_opportunities", "emails", "hours", "extra"}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _conn() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    # WAL 模式在 init_db 中设置一次即可持久生效；每条短连接只做轻量 pragma，避免反复加锁与刷盘。
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


@contextmanager
def _db() -> Iterator[sqlite3.Connection]:
    """Short-lived connection: commit on success, rollback on error, always close."""
    conn = _conn()
    try:
        yield conn
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        try:
            conn.close()
        except Exception:
            pass


def init_db() -> None:
    with _db() as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS tasks (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                mode TEXT NOT NULL DEFAULT 'live',
                status TEXT NOT NULL DEFAULT 'queued',
                params TEXT NOT NULL DEFAULT '{}',
                progress REAL NOT NULL DEFAULT 0,
                message TEXT NOT NULL DEFAULT '',
                error TEXT,
                total_queries INTEGER NOT NULL DEFAULT 0,
                done_queries INTEGER NOT NULL DEFAULT 0,
                places_found INTEGER NOT NULL DEFAULT 0,
                enriched_count INTEGER NOT NULL DEFAULT 0,
                ai_done_count INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                started_at TEXT,
                finished_at TEXT,
                owner_id TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS results (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT NOT NULL,
                place_key TEXT NOT NULL,
                name TEXT,
                category TEXT,
                industry TEXT,
                description TEXT,
                positioning TEXT,
                ai_opportunities TEXT,
                phone TEXT,
                website TEXT,
                emails TEXT,
                facebook TEXT,
                instagram TEXT,
                linkedin TEXT,
                twitter TEXT,
                youtube TEXT,
                tiktok TEXT,
                address TEXT,
                rating REAL,
                reviews INTEGER,
                price TEXT,
                hours TEXT,
                latitude REAL,
                longitude REAL,
                plus_code TEXT,
                maps_url TEXT,
                source_query TEXT,
                is_demo INTEGER NOT NULL DEFAULT 0,
                analyzed_by TEXT,
                extra TEXT,
                created_at TEXT,
                UNIQUE(task_id, place_key)
            );
            CREATE INDEX IF NOT EXISTS idx_results_task_key ON results(task_id, place_key);
            CREATE TABLE IF NOT EXISTS mail_versions (
                result_id INTEGER NOT NULL REFERENCES results(id) ON DELETE CASCADE,
                version INTEGER NOT NULL,
                current INTEGER NOT NULL CHECK(current IN (0, 1)),
                payload TEXT NOT NULL,
                PRIMARY KEY(result_id, version)
            );
            CREATE UNIQUE INDEX IF NOT EXISTS idx_mail_current
                ON mail_versions(result_id) WHERE current=1;
            CREATE TABLE IF NOT EXISTS logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT NOT NULL,
                ts TEXT NOT NULL,
                level TEXT NOT NULL DEFAULT 'info',
                message TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_logs_task ON logs(task_id, id);
            CREATE TABLE IF NOT EXISTS auto_send_rules (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                industry TEXT NOT NULL,
                schedule_type TEXT NOT NULL DEFAULT 'interval' CHECK(schedule_type IN ('interval', 'daily')),
                interval_minutes INTEGER NOT NULL DEFAULT 60,
                run_time TEXT NOT NULL DEFAULT '09:00',
                min_score INTEGER NOT NULL DEFAULT 80,
                batch_size INTEGER NOT NULL DEFAULT 1,
                account_id TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active', 'paused')),
                pick_strategy TEXT NOT NULL DEFAULT 'sequential' CHECK(pick_strategy IN ('sequential', 'random')),
                send_window TEXT NOT NULL DEFAULT 'any' CHECK(send_window IN ('any', 'na', 'cn')),
                anti_ban INTEGER NOT NULL DEFAULT 0 CHECK(anti_ban IN (0, 1)),
                daily_limit INTEGER NOT NULL DEFAULT 0,
                next_run_at TEXT,
                last_run_at TEXT,
                last_error TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            CREATE UNIQUE INDEX IF NOT EXISTS idx_auto_send_industry
                ON auto_send_rules(industry COLLATE NOCASE);
            CREATE TABLE IF NOT EXISTS auto_send_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                rule_id INTEGER NOT NULL,
                result_id INTEGER,
                task_id TEXT,
                company TEXT NOT NULL DEFAULT '',
                industry TEXT NOT NULL DEFAULT '',
                recipient TEXT NOT NULL DEFAULT '',
                score INTEGER,
                status TEXT NOT NULL CHECK(status IN ('sent', 'skipped', 'error')),
                message TEXT NOT NULL DEFAULT '',
                sent_from TEXT NOT NULL DEFAULT '',
                ts TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_auto_send_logs_rule ON auto_send_logs(rule_id, id);
            CREATE TABLE IF NOT EXISTS mail_hook_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                token TEXT NOT NULL,
                task_id TEXT NOT NULL,
                result_id INTEGER,
                company TEXT NOT NULL DEFAULT '',
                recipient TEXT NOT NULL DEFAULT '',
                subject TEXT NOT NULL DEFAULT '',
                ip TEXT NOT NULL DEFAULT '',
                user_agent TEXT NOT NULL DEFAULT '',
                referer TEXT NOT NULL DEFAULT '',
                seen INTEGER NOT NULL DEFAULT 0 CHECK(seen IN (0, 1)),
                ts TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_mail_hook_events_seen ON mail_hook_events(seen, id);
            CREATE INDEX IF NOT EXISTS idx_mail_hook_events_task ON mail_hook_events(task_id, id);
            CREATE TABLE IF NOT EXISTS quota_policy (
                id INTEGER PRIMARY KEY CHECK(id = 1),
                enabled INTEGER NOT NULL DEFAULT 0 CHECK(enabled IN (0, 1)),
                quota_total INTEGER NOT NULL DEFAULT 0,
                sub_type TEXT NOT NULL DEFAULT 'MONTHLY',
                period_start TEXT NOT NULL,
                period_end TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS quota_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                kind TEXT NOT NULL,
                detail TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_quota_events_created ON quota_events(id);
            """
        )
        cols = {row[1] for row in conn.execute("PRAGMA table_info(tasks)").fetchall()}
        if "owner_id" not in cols:
            conn.execute("ALTER TABLE tasks ADD COLUMN owner_id TEXT NOT NULL DEFAULT ''")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_owner ON tasks(owner_id, created_at)")
        # 自动发规则新增字段：发送方式 / 时间段 / 防封号 / 每天发送量（旧库补列）
        rule_cols = {row[1] for row in conn.execute("PRAGMA table_info(auto_send_rules)").fetchall()}
        for name, ddl in (
            ("pick_strategy", "TEXT NOT NULL DEFAULT 'sequential'"),
            ("send_window", "TEXT NOT NULL DEFAULT 'any'"),
            ("anti_ban", "INTEGER NOT NULL DEFAULT 0"),
            ("daily_limit", "INTEGER NOT NULL DEFAULT 0"),
        ):
            if name not in rule_cols:
                conn.execute(f"ALTER TABLE auto_send_rules ADD COLUMN {name} {ddl}")


# ---------------------------------------------------------------- tasks

def _task_row(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    try:
        d["params"] = json.loads(d.get("params") or "{}")
    except Exception:
        d["params"] = {}
    return d


def create_task(title: str, mode: str, params: dict, total_queries: int,
                status: str = "queued", owner_id: str = "") -> dict:
    tid = secrets.token_hex(4)
    now = now_iso()
    with _db() as conn:
        conn.execute(
            """INSERT INTO tasks (id, title, mode, status, params, progress, message, total_queries,
                                  created_at, started_at, finished_at, owner_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                tid, title[:200], mode, status, json.dumps(params, ensure_ascii=False),
                100 if status == "completed" else 0,
                "演示数据已就绪" if status == "completed" else "排队中",
                total_queries, now,
                now if status in ("running", "completed") else None,
                now if status == "completed" else None,
                str(owner_id or ""),
            ),
        )
    return get_task(tid)  # type: ignore[return-value]


def update_task(task_id: str, **fields: Any) -> None:
    bad = set(fields) - TASK_FIELDS
    if bad:
        raise ValueError(f"unknown task fields: {bad}")
    if not fields:
        return
    cols, vals = [], []
    for k, v in fields.items():
        if k == "params" and not isinstance(v, str):
            v = json.dumps(v, ensure_ascii=False)
        cols.append(f"{k} = ?")
        vals.append(v)
    vals.append(task_id)
    with _db() as conn:
        conn.execute(f"UPDATE tasks SET {', '.join(cols)} WHERE id = ?", vals)


def get_task(task_id: str) -> dict | None:
    with _db() as conn:
        row = conn.execute(
            """SELECT t.*, (SELECT COUNT(*) FROM results r WHERE r.task_id = t.id) AS results_count,
                      (SELECT COUNT(*) FROM results r WHERE r.task_id = t.id AND r.emails NOT IN ('', '[]', 'null')) AS email_count
               FROM tasks t WHERE t.id = ?""",
            (task_id,),
        ).fetchone()
    return _task_row(row) if row else None


def list_tasks(limit: int = 100, owner_id: str | None = None) -> list[dict]:
    with _db() as conn:
        if owner_id is not None:
            rows = conn.execute(
                """SELECT t.*, (SELECT COUNT(*) FROM results r WHERE r.task_id = t.id) AS results_count,
                          (SELECT COUNT(*) FROM results r WHERE r.task_id = t.id AND r.emails NOT IN ('', '[]', 'null')) AS email_count
                   FROM tasks t WHERE t.owner_id = ? ORDER BY t.created_at DESC, t.rowid DESC LIMIT ?""",
                (owner_id, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """SELECT t.*, (SELECT COUNT(*) FROM results r WHERE r.task_id = t.id) AS results_count,
                          (SELECT COUNT(*) FROM results r WHERE r.task_id = t.id AND r.emails NOT IN ('', '[]', 'null')) AS email_count
                   FROM tasks t ORDER BY t.created_at DESC, t.rowid DESC LIMIT ?""",
                (limit,),
            ).fetchall()
    return [_task_row(r) for r in rows]


def delete_task(task_id: str) -> bool:
    with _db() as conn:
        cur = conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
        # mail_versions (including archived feedback) cascades from results.
        conn.execute("DELETE FROM results WHERE task_id = ?", (task_id,))
        conn.execute("DELETE FROM logs WHERE task_id = ?", (task_id,))
        return cur.rowcount > 0


def recover_interrupted_tasks() -> int:
    now = now_iso()
    with _db() as conn:
        cur = conn.execute(
            """UPDATE tasks SET status = 'failed', error = '服务重启，任务中断', finished_at = ?, message = '服务重启，任务中断'
               WHERE status IN ('queued', 'running')""",
            (now,),
        )
        return cur.rowcount


# ---------------------------------------------------------------- logs

def add_log(task_id: str, message: str, level: str = "info") -> None:
    with _db() as conn:
        conn.execute(
            "INSERT INTO logs (task_id, ts, level, message) VALUES (?, ?, ?, ?)",
            (task_id, now_iso(), level, str(message)[:1000]),
        )


def get_logs(task_id: str, limit: int = 300) -> list[dict]:
    with _db() as conn:
        rows = conn.execute(
            "SELECT id, ts, level, message FROM logs WHERE task_id = ? ORDER BY id DESC LIMIT ?",
            (task_id, limit),
        ).fetchall()
    return [dict(r) for r in reversed(rows)]


# ---------------------------------------------------------------- results

def _encode(v: Any) -> Any:
    if isinstance(v, (list, dict)):
        return json.dumps(v, ensure_ascii=False)
    return v


def insert_result(task_id: str, place: dict) -> bool:
    data = {k: place.get(k) for k in RESULT_FIELDS if k in place}
    data.pop("created_at", None)
    data["created_at"] = now_iso()
    cols = ["task_id"] + list(data.keys())
    marks = ", ".join(["?"] * len(cols))
    vals = [task_id] + [_encode(v) for v in data.values()]
    with _db() as conn:
        cur = conn.execute(
            f"INSERT OR IGNORE INTO results ({', '.join(cols)}) VALUES ({marks})", vals
        )
        return cur.rowcount > 0


def update_result(task_id: str, place_key: str, fields: dict) -> None:
    fields = {k: v for k, v in fields.items() if k in RESULT_FIELDS and k not in ("place_key", "created_at")}
    if not fields:
        return
    sets = ", ".join(f"{k} = ?" for k in fields)
    vals = [_encode(v) for v in fields.values()] + [task_id, place_key]
    with _db() as conn:
        conn.execute(f"UPDATE results SET {sets} WHERE task_id = ? AND place_key = ?", vals)


def _result_row(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    for key in JSON_RESULT_FIELDS:
        raw = d.get(key)
        if key == "emails" or key == "ai_opportunities":
            try:
                val = json.loads(raw) if raw else []
                d[key] = val if isinstance(val, list) else []
            except Exception:
                d[key] = []
        elif key == "hours":
            try:
                val = json.loads(raw) if raw else {}
                d[key] = val if isinstance(val, dict) else {}
            except Exception:
                d[key] = {}
        else:
            try:
                val = json.loads(raw) if raw else {}
                d[key] = val if isinstance(val, dict) else {}
            except Exception:
                d[key] = {}
    return d


def get_results(task_id: str) -> list[dict]:
    with _db() as conn:
        rows = conn.execute("SELECT * FROM results WHERE task_id = ? ORDER BY id", (task_id,)).fetchall()
    return [_result_row(r) for r in rows]


def page_results(task_id: str, q: str = "", limit: int = 50, offset: int = 0) -> tuple[list[dict], int]:
    where = "task_id = ?"
    params: list[Any] = [task_id]
    q = (q or "").strip()
    if q:
        # 转义 LIKE 通配符，避免用户输入的 % _ \ 影响匹配语义
        escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        like = f"%{escaped}%"
        like_cols = ("name", "industry", "category", "address", "phone", "emails", "website", "positioning")
        where += " AND (" + " OR ".join(f"{col} LIKE ? ESCAPE '\\'" for col in like_cols) + ")"
        params += [like] * len(like_cols)
    with _db() as conn:
        total = conn.execute(f"SELECT COUNT(*) FROM results WHERE {where}", params).fetchone()[0]
        rows = conn.execute(
            f"SELECT * FROM results WHERE {where} ORDER BY id LIMIT ? OFFSET ?",
            params + [limit, offset],
        ).fetchall()
    return [_result_row(r) for r in rows], int(total)


def count_results(task_id: str) -> int:
    with _db() as conn:
        return int(conn.execute("SELECT COUNT(*) FROM results WHERE task_id = ?", (task_id,)).fetchone()[0])


def count_tasks() -> int:
    with _db() as conn:
        return int(conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0])
