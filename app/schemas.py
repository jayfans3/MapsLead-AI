"""Pydantic schemas for the HTTP API."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator


class TaskCreate(BaseModel):
    keywords: list[str] = Field(default_factory=list)
    locations: list[str] = Field(default_factory=list)
    queries: list[str] = Field(default_factory=list)
    max_results: int = Field(20, ge=1, le=300)
    enrich: bool = True
    proxy: str | None = None
    headless: bool = True
    demo: bool = False
    concurrency: int = Field(6, ge=1, le=12)
    hl: str = "en"
    gl: str = ""

    @field_validator("keywords", "locations", "queries")
    @classmethod
    def _clean_list(cls, v: list[str]) -> list[str]:
        out, seen = [], set()
        for item in v or []:
            s = " ".join(str(item).split()).strip()
            if s and s.lower() not in seen:
                seen.add(s.lower())
                out.append(s)
        return out

    @field_validator("proxy")
    @classmethod
    def _clean_proxy(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = str(v).strip()
        return v or None

    @field_validator("hl")
    @classmethod
    def _clean_hl(cls, v: str) -> str:
        v = (v or "en").strip().lower()
        return v if len(v) == 2 and v.isalpha() else "en"

    @field_validator("gl")
    @classmethod
    def _clean_gl(cls, v: str) -> str:
        v = (v or "").strip().lower()
        return v if len(v) == 2 and v.isalpha() else ""


class SettingsUpdate(BaseModel):
    base_url: str | None = None
    model: str | None = None
    api_key: str | None = None
    clear_key: bool = False


class SettingsTest(BaseModel):
    """Optional unsaved overrides for POST /api/settings/test (never persisted)."""
    base_url: str | None = None
    model: str | None = None
    api_key: str | None = None


class MailAccount(BaseModel, extra="forbid"):
    """一个发件邮箱账号；password 留空表示沿用已保存的密码。"""
    id: str = ""
    name: str = ""
    email: str = ""
    auth: Literal["password", "oauth"] = "password"
    protocol: Literal["smtp", "smtps", "smtp_plain"] = "smtp"
    host: str = ""
    port: int | None = Field(default=None, ge=1, le=65535)
    username: str = ""
    password: str = ""
    oauth_client_id: str = Field(default="", max_length=128)
    oauth_tenant: str = Field(default="", max_length=64)
    is_default: bool = False


class MailAccountList(BaseModel, extra="forbid"):
    accounts: list[MailAccount] = Field(default_factory=list, max_length=20)


class MailAccountTest(BaseModel, extra="forbid"):
    """测试用的账号字段（不落盘）；带 id 时可沿用已保存的密码。"""
    account: MailAccount


class SendMail(BaseModel, extra="forbid"):
    version: int = Field(strict=True, gt=0)
    account_id: str = Field(min_length=1, max_length=64)
