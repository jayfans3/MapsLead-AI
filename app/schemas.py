"""Pydantic schemas for the HTTP API."""
from __future__ import annotations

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
