"""Task-scoped, locally reviewed drafts. No mail transport."""
from __future__ import annotations

import json
import re
from typing import Annotated, Literal

from fastapi import APIRouter, Body, HTTPException, Path
from pydantic import BaseModel, Field

from . import db, mail_content

router = APIRouter(prefix="/api", tags=["Mail"])
MAX_ID = 2**63 - 1
EDIT_FIELDS = ("recipient", "subject", "body", "solution", "pitch", "example")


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


@router.get("/tasks/{task_id}/mail")
def candidates(task_id: str) -> dict:
    with db._db() as conn:
        conn.execute("BEGIN")
        task = conn.execute("SELECT mode FROM tasks WHERE id=?", (task_id,)).fetchone()
        if not task:
            raise HTTPException(404, "任务不存在")
        rows = conn.execute(
            """SELECT r.id, r.name, r.industry, r.address, r.emails, r.rating, r.reviews,
                      r.ai_opportunities, r.is_demo, m.version, m.payload
               FROM results r LEFT JOIN mail_versions m ON m.result_id=r.id AND m.current=1
               WHERE r.task_id=? ORDER BY r.id""", (task_id,)
        ).fetchall()
    items = []
    for row in rows:
        place = db._result_row(row)
        item = {k: place[k] for k in row.keys() if k not in ("version", "payload")}
        for key in ("name", "industry", "address"):
            item[key] = item[key] or ""
        item["is_demo"] = int(task["mode"] == "demo" or bool(item["is_demo"]))
        item["mail"] = _read(row) if row["payload"] else None
        items.append(item)
    return {"items": items}


_SELECT = """SELECT r.*, m.version, m.payload FROM results r
             JOIN tasks t ON t.id=r.task_id
             LEFT JOIN mail_versions m ON m.result_id=r.id AND m.current=1
             WHERE r.task_id=? AND r.id=?"""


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
                mail = _draft(place, mail_content.generate(place), 1)
                _write(conn, mail)
                items.append(mail)
    return {"items": items}


@router.post("/tasks/{task_id}/mail/{result_id}")
def change_mail(task_id: str, result_id: Annotated[int, Path(gt=0, le=MAX_ID)],
                body: Annotated[Edit | Review | Feedback, Body(discriminator="action")]) -> dict:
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
                      else mail_content.optimize(place, {key: old[key] for key in EDIT_FIELDS}))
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
