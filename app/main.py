"""FastAPI application: REST API, static frontend and task lifecycle."""
from __future__ import annotations

import asyncio
import logging
import mimetypes
import os
import re
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from bs4 import BeautifulSoup
from fastapi import Body, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from . import bridge, db, quota
from .ai import engine_label, outreach_for, test_llm
from .config import (
    APP_NAME,
    DEFAULT_SETTINGS,
    DEFAULT_UI_LANGUAGE,
    STATIC_DIR,
    UI_LANGUAGES,
    VERSION,
    internal_endpoint,
    llm_configured,
    load_settings,
    mask_proxy,
    mask_secret,
    save_settings,
)
from .demo_data import demo_queries
from .exporter import export_csv, export_json, export_xlsx
from .manager import TaskManager
from .mail import router as mail_router
from .auto_send import AutoSendScheduler, router as auto_send_router
from .keywords import router as keywords_router
from .hooks import router as hooks_router
from .quota import router as quota_router
from .schemas import SettingsTest, SettingsUpdate, TaskCreate

logger = logging.getLogger("mapslead.main")

# ---------------------------------------------------------------- google probe cache
GOOGLE_CACHE_TTL = 60.0
GOOGLE_TIMEOUT = 3.0
_google_cache: tuple[float, tuple[bool, bool]] | None = None
_google_pending: asyncio.Task[tuple[bool, bool]] | None = None


def _is_maps_page(html: str) -> bool:
    # Maps bundles include challenge and consent strings even on successful loads.
    page = BeautifulSoup(html, "lxml")
    visible = " ".join(page.stripped_strings).lower()
    if re.search(r"captcha|unusual traffic|before you continue|access denied|proxy error|bad gateway|异常流量|人机验证", visible):
        return False
    if page.select_one('form[id*="captcha" i], form[action*="/sorry/" i], '
                       'form[action*="captcha" i], form[action*="consent.google.com" i], '
                       'input[name*="captcha" i], .g-recaptcha, iframe[src*="recaptcha" i]'):
        return False
    title = page.title.get_text(strip=True).lower() if page.title else ""
    return title == "google maps" or (
        "<html" in html and "app_initialization_state" in html and "/maps/" in html
    )


def _probe_maps(timeout: float, *, via_proxy: bool) -> bool:
    try:
        deadline = time.monotonic() + timeout
        with httpx.stream(
            "GET", "https://www.google.com/maps", timeout=timeout,
            proxy="http://127.0.0.1:7890" if via_proxy else None,
            trust_env=False, follow_redirects=False, headers={"Accept-Language": "en-US"},
        ) as response:
            if response.status_code != 200 or response.headers.get("content-type", "").split(";")[0].strip().lower() != "text/html":
                return False
            data = bytearray()
            for chunk in response.iter_bytes(16384):
                if time.monotonic() > deadline:
                    return False
                data.extend(chunk)
                if len(data) >= 512 * 1024:
                    break
        return _is_maps_page(data.decode("utf-8", errors="ignore").lower())
    except Exception:
        return False


def _probe_google(timeout: float = 3.0) -> bool:
    return _probe_maps(timeout, via_proxy=False)


def _probe_google_proxy(timeout: float = 3.0) -> bool:
    return _probe_maps(timeout, via_proxy=True)


async def _bounded_probe(probe) -> bool:
    try:
        async with asyncio.timeout(GOOGLE_TIMEOUT):
            return await asyncio.to_thread(probe, GOOGLE_TIMEOUT) is True
    except Exception:
        return False


async def _refresh_google() -> tuple[bool, bool]:
    global _google_cache, _google_pending
    direct, proxy = await asyncio.gather(_bounded_probe(_probe_google), _bounded_probe(_probe_google_proxy))
    # A reset during the probes must not repopulate the cache with stale results.
    if _google_pending is asyncio.current_task():
        _google_cache = time.monotonic(), (direct, proxy)
        _google_pending = None
    return direct, proxy


async def _google_status() -> tuple[bool, bool]:
    global _google_pending
    if _google_cache and time.monotonic() - _google_cache[0] < GOOGLE_CACHE_TTL:
        return _google_cache[1]
    if not _google_pending or _google_pending.done() or _google_pending.get_loop() is not asyncio.get_running_loop():
        _google_pending = asyncio.create_task(_refresh_google())
    return await asyncio.shield(_google_pending)


async def google_reachable() -> bool:
    return (await _google_status())[0]


def reset_google_cache() -> None:
    global _google_cache, _google_pending
    _google_cache = _google_pending = None


# ---------------------------------------------------------------- lifespan

@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    manager = TaskManager()
    await manager.start()
    scheduler = AutoSendScheduler()
    await scheduler.start()
    app.state.manager = manager
    app.state.auto_send_scheduler = scheduler
    try:
        yield
    finally:
        await scheduler.stop()
        await manager.stop()


app = FastAPI(title=APP_NAME, version=VERSION, lifespan=lifespan)


@app.middleware("http")
async def subscriber_task_scope(request: Request, call_next):
    """Keep task-scoped APIs (including mail drafts) inside the subscriber's own tasks."""
    ident = bridge.identity_from_request(request)
    if ident["mode"] == "subscriber":
        match = re.search(r"/api/tasks/([^/]+)", request.url.path)
        if match:
            task = db.get_task(match.group(1))
            if not task or str(task.get("owner_id") or "") != str(ident["uid"]):
                return JSONResponse({"detail": "任务不存在"}, status_code=404)
    return await call_next(request)


app.include_router(mail_router)
app.include_router(auto_send_router)
app.include_router(keywords_router)
app.include_router(hooks_router)
app.include_router(quota_router)
app.include_router(bridge.router)

# Windows registry may map .js to text/plain; force correct MIME types before StaticFiles mounts.
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/css", ".css")
STATIC_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def _manager(request: Request) -> TaskManager:
    return request.app.state.manager


# ---------------------------------------------------------------- helpers

def build_queries(keywords: list[str], locations: list[str], queries: list[str]) -> list[str]:
    """queries first; else keywords x locations as 'kw in loc'; else keywords; dedupe, max 100."""
    raw: list[str] = []
    if queries:
        raw = list(queries)
    elif keywords and locations:
        raw = [f"{kw} in {loc}" for kw in keywords for loc in locations]
    elif keywords:
        raw = list(keywords)
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        s = " ".join(str(item or "").split()).strip()
        if not s:
            continue
        key = s.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(s)
        if len(out) >= 100:
            break
    return out


def _public_task(task: dict | None) -> dict | None:
    if not task:
        return None
    t = dict(task)
    params = t.get("params")
    if isinstance(params, dict):
        params = dict(params)
        if params.get("proxy"):
            params["proxy"] = mask_proxy(str(params.get("proxy")))
        t["params"] = params
    else:
        t["params"] = {}
    t.setdefault("error", None)
    return t


def _get_task_or_404(task_id: str, request: Request | None = None) -> dict:
    task = db.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    if request is not None:
        ident = bridge.identity_from_request(request)
        if ident["mode"] == "subscriber" and str(task.get("owner_id") or "") != str(ident["uid"]):
            raise HTTPException(status_code=404, detail="任务不存在")
    return task


def _settings_payload() -> dict[str, Any]:
    s = load_settings()
    api_key = "" if internal_endpoint(s.get("base_url") or "") else str(s.get("api_key") or "")
    return {
        "base_url": s.get("base_url") or DEFAULT_SETTINGS["base_url"],
        "model": s.get("model") or DEFAULT_SETTINGS["model"],
        "api_key_masked": mask_secret(api_key),
        "configured": llm_configured(s),
        "engine_label": engine_label(s),
        "ui_language": s.get("ui_language") or DEFAULT_UI_LANGUAGE,
    }


# ---------------------------------------------------------------- pages

@app.get("/", include_in_schema=False)
async def index(request: Request) -> Response:
    raw_token = request.query_params.get("token") or ""
    if raw_token:
        try:
            bridge.verify_token(raw_token)
        except ValueError:
            return HTMLResponse(
                "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><title>Workspace access</title></head>"
                "<body style=\"font-family:system-ui;padding:40px\"><h1>Workspace link expired</h1>"
                "<p>Please sign in on SOONZEN and open your workspace again.</p>"
                "<p><a href=\"https://www.soonzen.com/dashboard/\">Open Dashboard</a></p></body></html>",
                status_code=401,
            )
        resp = RedirectResponse(url=os.getenv("PUBLIC_BASE_URL", "/google").rstrip("/") + "/", status_code=302)
        bridge.set_session_cookie(resp, raw_token)
        return resp
    ident = bridge.identity_from_request(request)
    if ident["mode"] == "anonymous" and os.getenv("MAPLEAD_REQUIRE_WP_TOKEN", "0") == "1":
        return RedirectResponse(
            url=os.getenv("MAPLEAD_LOGIN_URL", "https://www.soonzen.com/dashboard/"),
            status_code=302,
        )
    index_file = Path(STATIC_DIR) / "index.html"
    if index_file.exists():
        return FileResponse(str(index_file))
    return HTMLResponse(
        "<!doctype html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
        "<title>MapsLead AI</title></head><body style=\"font-family:sans-serif;padding:32px\">"
        "<h1>MapsLead AI 后端已启动</h1>"
        "<p>前端静态文件尚未就绪（app/static/index.html 不存在）。</p>"
        "<p>API 文档：<a href=\"/docs\">/docs</a> · 健康检查：<a href=\"/api/health\">/api/health</a></p>"
        "</body></html>"
    )


# ---------------------------------------------------------------- health & settings

@app.get("/api/health")
async def api_health() -> dict[str, Any]:
    s = load_settings()
    configured = llm_configured(s)
    reachable, proxy_reachable = await _google_status()
    return {
        "app": APP_NAME,
        "version": VERSION,
        "google_reachable": reachable,
        "google_proxy_reachable": proxy_reachable,
        "llm_configured": configured,
        "llm_model": s.get("model") or DEFAULT_SETTINGS["model"],
        "llm_engine_label": engine_label(s),
    }


@app.get("/api/settings")
async def api_get_settings() -> dict[str, Any]:
    return _settings_payload()


def _effective_settings(body: SettingsUpdate | SettingsTest) -> dict[str, str]:
    current = load_settings()
    new = dict(current)
    for field in ("base_url", "model"):
        value = getattr(body, field)
        if value is not None and (value.strip() or isinstance(body, SettingsUpdate)):
            new[field] = value.strip() or DEFAULT_SETTINGS[field]
    if new["base_url"].rstrip("/") != current["base_url"].rstrip("/"):
        new["api_key"] = ""
    if internal_endpoint(new["base_url"]) or getattr(body, "clear_key", False):
        new["api_key"] = ""
    elif body.api_key and body.api_key.strip():
        new["api_key"] = body.api_key.strip()
    if isinstance(body, SettingsUpdate):
        lang = (body.ui_language or "").strip()
        if lang in UI_LANGUAGES:
            new["ui_language"] = lang
    else:
        # 连接测试只用 LLM 相关参数，不携带界面语言。
        new.pop("ui_language", None)
    return new


@app.put("/api/settings")
async def api_put_settings(body: SettingsUpdate) -> dict[str, Any]:
    save_settings(_effective_settings(body))
    return _settings_payload()


@app.post("/api/settings/test")
async def api_test_settings(body: SettingsTest | None = Body(default=None)) -> dict[str, Any]:
    # 传入的非空值仅用于本次测试（不落盘）；缺省/留空则使用已保存配置
    effective = _effective_settings(body or SettingsTest())
    started = time.perf_counter()
    ok, message = await test_llm(effective)
    latency_ms = int((time.perf_counter() - started) * 1000)
    return {"ok": bool(ok), "message": message, "latency_ms": latency_ms}


# ---------------------------------------------------------------- tasks

@app.get("/api/tasks")
async def api_list_tasks(request: Request) -> dict[str, Any]:
    ident = bridge.identity_from_request(request)
    owner = str(ident["uid"]) if ident["mode"] == "subscriber" else None
    tasks = [_public_task(t) for t in db.list_tasks(100, owner_id=owner)]
    return {"tasks": tasks}


@app.post("/api/tasks", status_code=201)
async def api_create_task(body: TaskCreate, request: Request) -> dict[str, Any]:
    manager = _manager(request)
    ident = bridge.identity_from_request(request)
    owner = str(ident["uid"]) if ident["mode"] == "subscriber" else ""
    raw_proxy = body.proxy
    if body.demo:
        queries = demo_queries()
        mode = "demo"
        title = "离线演示 · 海外企业线索"
        params: dict[str, Any] = {
            "demo": True,
            "queries": queries,
            "max_results": 4,
            "enrich": True,
            "proxy": mask_proxy(raw_proxy) if raw_proxy else None,
            "lang": body.lang,
        }
        task = db.create_task(title, mode, params, total_queries=len(queries), status="queued", owner_id=owner)
        db.add_log(task["id"], f"离线演示任务已创建（{len(queries)} 个搜索词 × 4 家虚构企业）")
        await manager.submit(task["id"], proxy=None)
        return _public_task(db.get_task(task["id"]))  # type: ignore[return-value]

    queries = build_queries(body.keywords, body.locations, body.queries)
    if not queries:
        raise HTTPException(
            status_code=400,
            detail="没有有效的搜索词：请填写搜索词（queries），或填写关键词与地区（keywords / locations）。",
        )
    if ident["mode"] == "subscriber":
        gate = bridge.quota_gate(ident["uid"], demo=False)
        if not gate["allowed"]:
            raise HTTPException(status_code=402, detail=gate["detail"])
    if len(queries) == 1:
        title = queries[0]
    else:
        title = f"{queries[0]} 等 {len(queries)} 个搜索词"
    params = {
        "demo": False,
        "keywords": list(body.keywords),
        "locations": list(body.locations),
        "queries": queries,
        "max_results": body.max_results,
        "enrich": body.enrich,
        "headless": body.headless,
        "concurrency": body.concurrency,
        "hl": body.hl,
        "gl": body.gl,
        "lang": body.lang,
        "proxy": mask_proxy(raw_proxy) if raw_proxy else None,
    }
    task = db.create_task(title, "live", params, total_queries=len(queries), status="queued", owner_id=owner)
    db.add_log(task["id"], f"真实抓取任务已创建：{len(queries)} 个搜索词，每词最多 {body.max_results} 条")
    await manager.submit(task["id"], proxy=raw_proxy)
    return _public_task(db.get_task(task["id"]))  # type: ignore[return-value]


@app.get("/api/tasks/{task_id}")
async def api_get_task(task_id: str, request: Request) -> dict[str, Any]:
    task = _get_task_or_404(task_id, request)
    return _public_task(task)  # type: ignore[return-value]


@app.post("/api/tasks/{task_id}/cancel")
async def api_cancel_task(task_id: str, request: Request) -> dict[str, Any]:
    _get_task_or_404(task_id, request)
    manager = _manager(request)
    task = await manager.cancel(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    return _public_task(task)  # type: ignore[return-value]


@app.delete("/api/tasks/{task_id}")
async def api_delete_task(task_id: str, request: Request) -> dict[str, Any]:
    task = _get_task_or_404(task_id, request)
    if task.get("status") in ("queued", "running"):
        raise HTTPException(status_code=409, detail="任务正在排队或执行中，请先取消后再删除。")
    db.delete_task(task_id)
    manager = _manager(request)
    forget = getattr(manager, "forget", None)
    if callable(forget):
        forget(task_id)
    return {"ok": True}


@app.get("/api/tasks/{task_id}/logs")
async def api_task_logs(
    task_id: str, request: Request, limit: int = Query(300, ge=1, le=2000)
) -> dict[str, Any]:
    _get_task_or_404(task_id, request)
    return {"logs": db.get_logs(task_id, limit)}


@app.get("/api/tasks/{task_id}/results")
async def api_task_results(
    task_id: str,
    request: Request,
    q: str = Query(""),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    _get_task_or_404(task_id, request)
    items, total = db.page_results(task_id, q=q, limit=limit, offset=offset)
    for item in items:
        extra = item["extra"]
        extra["outreach"] = outreach_for(item, None if item["is_demo"] else extra.get("outreach"))
    return {"items": items, "total": total, "limit": limit, "offset": offset}


EXPORT_FORMATS = {
    "csv": ("text/csv; charset=utf-8", "csv"),
    "xlsx": ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "xlsx"),
    "json": ("application/json; charset=utf-8", "json"),
}


@app.get("/api/tasks/{task_id}/export")
async def api_task_export(task_id: str, request: Request, format: str = Query("csv")) -> Response:
    _get_task_or_404(task_id, request)
    fmt = (format or "").strip().lower()
    if fmt not in EXPORT_FORMATS:
        raise HTTPException(status_code=400, detail="不支持的导出格式，仅支持 csv、xlsx、json。")
    results = db.get_results(task_id)
    if not results:
        raise HTTPException(status_code=400, detail="该任务暂无可导出的结果。")
    if fmt == "csv":
        data = await asyncio.to_thread(export_csv, results)
    elif fmt == "xlsx":
        data = await asyncio.to_thread(export_xlsx, results)
    else:
        data = await asyncio.to_thread(export_json, results)
    media_type, ext = EXPORT_FORMATS[fmt]
    filename = f"mapslead_{task_id}.{ext}"
    headers = {"Content-Disposition": f'attachment; filename="{filename}"'}
    return Response(content=data, media_type=media_type, headers=headers)
