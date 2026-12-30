"""Background task manager: single worker queue running demo or live pipelines."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import time
from typing import Any
from urllib.parse import quote, unquote, urlsplit

import httpx

from . import db
from .ai import (
    ANALYZED_HEURISTIC,
    analyze_company,
    analyze_company_heuristic,
    engine_label,
    outreach_for,
)
from .config import llm_configured, load_settings, mask_proxy
from .demo_data import DEMO_GROUPS

logger = logging.getLogger("mapslead.manager")

SOCIAL_KEYS = ("facebook", "instagram", "linkedin", "twitter", "youtube", "tiktok")
TEXT_RESULT_FIELDS = (
    "category", "industry", "description", "positioning", "phone", "website",
    "facebook", "instagram", "linkedin", "twitter", "youtube", "tiktok",
    "address", "price", "plus_code", "analyzed_by",
)


class TaskCancelled(Exception):
    """Raised at cancellation checkpoints inside a running task."""


def _safe_error(exc: BaseException) -> str:
    msg = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
    msg = re.sub(r"(://[^/\s:@]+):([^/\s@]+)@", r"\1:***@", msg)
    # 无 scheme 的 user:pass@host 形式
    msg = re.sub(r"(?<![\w:/])([A-Za-z0-9._~%\-]+):([^\s@/]+)@", r"\1:***@", msg)
    msg = re.sub(r"(Bearer\s+)[A-Za-z0-9._\-]{6,}", r"\1***", msg, flags=re.I)
    return msg[:500]


def _scrub_proxy_text(text: str, proxy: str | None) -> str:
    """Remove raw proxy credentials from log/error text."""
    text = str(text or "")
    raw = str(proxy or "").strip()
    if raw:
        text = text.replace(raw, mask_proxy(raw))
    return text


def _build_httpx_proxy_url(
    scheme: str,
    host: str,
    port: int | None,
    username: str | None,
    password: str | None,
) -> str:
    scheme = (scheme or "http").lower()
    if scheme in ("socks5h", "socks"):
        scheme = "socks5"
    if scheme not in ("http", "https", "socks5"):
        raise ValueError(f"不支持的代理协议: {scheme}")
    host = (host or "").strip()
    if not host:
        raise ValueError("代理地址缺少主机名")
    host_part = f"[{host}]" if ":" in host and not host.startswith("[") else host
    netloc = f"{host_part}:{port}" if port else host_part
    if username is not None and str(username) != "":
        userinfo = quote(str(username), safe="")
        if password is not None:
            userinfo += ":" + quote(str(password), safe="")
        netloc = f"{userinfo}@{netloc}"
    return f"{scheme}://{netloc}"


def _parse_proxy_manual(raw: str) -> dict[str, Any]:
    """Fallback proxy parser that tolerates unencoded # ? / in the password."""
    if "://" in raw:
        scheme, rest = raw.split("://", 1)
    else:
        scheme, rest = "http", raw
    userinfo = ""
    at = rest.rfind("@")
    if at != -1:
        userinfo, rest = rest[:at], rest[at + 1 :]
    rest = rest.strip("/")
    if rest.startswith("["):
        end = rest.find("]")
        if end == -1:
            raise ValueError("代理地址缺少 ]")
        host = rest[1:end]
        tail = rest[end + 1 :]
        port_str = tail[1:] if tail.startswith(":") else ""
    else:
        host, _, port_str = rest.partition(":")
    if not host:
        raise ValueError("代理地址缺少主机名")
    port = None
    if port_str:
        if not port_str.isdigit():
            raise ValueError("代理端口无效")
        port = int(port_str)
    if not port:
        raise ValueError("代理地址缺少端口")
    username = password = None
    if userinfo:
        if ":" in userinfo:
            u, p = userinfo.split(":", 1)
            username, password = unquote(u), unquote(p)
        else:
            username = unquote(userinfo)
    return {"scheme": scheme, "host": host, "port": port, "username": username, "password": password}


def normalize_httpx_proxy(proxy: str | None) -> str | None:
    """Normalize a user-supplied proxy into a safe ``scheme://user:pass@host:port`` for httpx."""
    if not proxy:
        return None
    raw = str(proxy).strip()
    if not raw:
        return None
    cfg: dict[str, Any] | None = None
    try:
        from .scraper.maps import parse_proxy  # 延迟导入，避免 scraper 未就绪时无法启动
        parsed = parse_proxy(raw)
        if isinstance(parsed, dict) and parsed.get("server"):
            sp = urlsplit(str(parsed["server"]))
            cfg = {
                "scheme": sp.scheme or "http",
                "host": sp.hostname or "",
                "port": sp.port,
                "username": parsed.get("username"),
                "password": parsed.get("password"),
            }
    except Exception:
        cfg = None
    if not cfg or not cfg.get("host") or not cfg.get("port"):
        cfg = _parse_proxy_manual(raw)
    return _build_httpx_proxy_url(
        str(cfg.get("scheme") or "http"),
        str(cfg.get("host") or ""),
        cfg.get("port"),
        cfg.get("username"),
        cfg.get("password"),
    )


def _to_float(value: Any) -> float | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _to_int(value: Any) -> int | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def normalize_scraped_place(place: dict, brief: dict, key: str, query: str) -> dict:
    """Fill contract defaults for a place dict coming from the scraper."""
    out = dict(place or {})
    out["place_key"] = str(out.get("place_key") or key)
    out["name"] = str(out.get("name") or brief.get("name") or "").strip()
    for field in TEXT_RESULT_FIELDS:
        if out.get(field) is None:
            out[field] = ""
    out["maps_url"] = out.get("maps_url") or brief.get("href") or ""
    out["source_query"] = out.get("source_query") or query
    out["is_demo"] = 0
    # 初始抓取结果：分析字段为空，等待 AI 分析阶段填充
    out["industry"] = ""
    out["positioning"] = ""
    out["ai_opportunities"] = []
    out["emails"] = []
    out["analyzed_by"] = ""
    out["hours"] = out.get("hours") if isinstance(out.get("hours"), dict) else {}
    out["extra"] = out.get("extra") if isinstance(out.get("extra"), dict) else {}
    out["rating"] = _to_float(out.get("rating"))
    out["reviews"] = _to_int(out.get("reviews"))
    out["latitude"] = _to_float(out.get("latitude"))
    out["longitude"] = _to_float(out.get("longitude"))
    return out


class TaskManager:
    def __init__(self) -> None:
        self._queue: asyncio.Queue[str] = asyncio.Queue()
        self._worker_task: asyncio.Task | None = None
        self._cancel_events: dict[str, asyncio.Event] = {}
        self._runtime_proxy: dict[str, str | None] = {}
        self._current_task_id: str | None = None
        self._stopping = False
        try:
            self.demo_speed = max(0.0, min(2.0, float(os.getenv("MAPS_DEMO_SPEED", "1") or "1")))
        except ValueError:
            self.demo_speed = 1.0

    # ------------------------------------------------------------ lifecycle

    async def start(self) -> None:
        db.init_db()
        recovered = db.recover_interrupted_tasks()
        if recovered:
            logger.warning("Marked %d interrupted task(s) as failed after restart", recovered)
        self._stopping = False
        if self._worker_task is None or self._worker_task.done():
            self._worker_task = asyncio.create_task(self._worker_loop(), name="mapslead-worker")

    async def stop(self) -> None:
        self._stopping = True
        worker = self._worker_task
        self._worker_task = None
        if worker is not None and not worker.done():
            worker.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await worker

    # ------------------------------------------------------------ public API

    async def submit(self, task_id: str, *, proxy: str | None = None) -> None:
        """Queue a task for execution. ``proxy`` stays in memory only (never persisted raw)."""
        self._runtime_proxy[task_id] = proxy
        await self._queue.put(task_id)

    def forget(self, task_id: str) -> None:
        """Drop in-memory state for a deleted task."""
        self._runtime_proxy.pop(task_id, None)
        self._cancel_events.pop(task_id, None)

    async def cancel(self, task_id: str) -> dict | None:
        task = db.get_task(task_id)
        if not task:
            return None
        status = task.get("status")
        if status not in ("queued", "running"):
            return task
        event = self._cancel_events.setdefault(task_id, asyncio.Event())
        event.set()
        if status == "queued" and task_id != self._current_task_id:
            # 尚未被 worker 取走：直接标记取消
            db.update_task(task_id, status="cancelled", message="已取消", finished_at=db.now_iso())
            self._runtime_proxy.pop(task_id, None)
            db.add_log(task_id, "任务已取消（尚未开始执行）", "warning")
            return db.get_task(task_id)
        return db.get_task(task_id)

    # ------------------------------------------------------------ worker

    async def _worker_loop(self) -> None:
        while not self._stopping:
            try:
                task_id = await self._queue.get()
            except asyncio.CancelledError:
                return
            try:
                await self._process_task(task_id)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception("Worker crashed while processing task %s", task_id)
                # best-effort：避免任务永远停在 queued/running
                try:
                    cur = db.get_task(task_id)
                    if cur and cur.get("status") in ("queued", "running"):
                        text = _safe_error(exc)
                        db.update_task(
                            task_id, status="failed", message="任务失败", error=text,
                            finished_at=db.now_iso(),
                        )
                        db.add_log(task_id, f"任务失败：{text}", "error")
                except Exception:
                    logger.exception("Failed to mark task %s as failed", task_id)
                finally:
                    self._runtime_proxy.pop(task_id, None)
                    self._cancel_events.pop(task_id, None)
            finally:
                self._queue.task_done()

    async def _process_task(self, task_id: str) -> None:
        task = db.get_task(task_id)
        if not task or task.get("status") != "queued":
            self._runtime_proxy.pop(task_id, None)
            self._cancel_events.pop(task_id, None)
            return
        event = self._cancel_events.setdefault(task_id, asyncio.Event())
        if event.is_set():
            db.update_task(task_id, status="cancelled", message="已取消", finished_at=db.now_iso())
            self._runtime_proxy.pop(task_id, None)
            self._cancel_events.pop(task_id, None)
            return
        params = task.get("params") if isinstance(task.get("params"), dict) else {}
        proxy = self._runtime_proxy.get(task_id) or params.get("proxy") or None
        self._current_task_id = task_id
        try:
            db.update_task(
                task_id, status="running", started_at=db.now_iso(), progress=1,
                message="开始执行", error=None,
            )
            mode_label = "离线演示" if task.get("mode") == "demo" else "真实抓取"
            db.add_log(task_id, f"任务开始执行（模式：{mode_label}）")
            if task.get("mode") == "demo":
                await self._run_demo(task_id, event)
            else:
                await self._run_live(task_id, event, proxy)
        except TaskCancelled:
            count = db.count_results(task_id)
            msg = "已取消" + (f"（已保留 {count} 条结果）" if count else "")
            db.update_task(
                task_id, status="cancelled", message=msg, finished_at=db.now_iso()
            )
            db.add_log(task_id, msg, "warning")
        except Exception as exc:
            text = _safe_error(exc)
            logger.warning("Task %s failed: %s", task_id, text)
            db.update_task(
                task_id, status="failed", message="任务失败", error=text, finished_at=db.now_iso()
            )
            db.add_log(task_id, f"任务失败：{text}", "error")
        finally:
            self._current_task_id = None
            self._runtime_proxy.pop(task_id, None)
            self._cancel_events.pop(task_id, None)

    # ------------------------------------------------------------ helpers

    def _check_cancel(self, event: asyncio.Event | None) -> None:
        if event is not None and event.is_set():
            raise TaskCancelled()

    async def _sleep(self, seconds: float, event: asyncio.Event | None) -> None:
        if seconds <= 0:
            self._check_cancel(event)
            return
        if event is None:
            await asyncio.sleep(seconds)
            return
        try:
            await asyncio.wait_for(event.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            return
        raise TaskCancelled()

    async def _run_batch(self, coros: list[Any], event: asyncio.Event | None) -> None:
        """Run coroutines concurrently; on cancel/error cancel siblings before propagating."""
        tasks = [asyncio.create_task(c) for c in coros]
        pending: set[asyncio.Task] = set(tasks)
        first_error: BaseException | None = None
        try:
            while pending:
                done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    if task.cancelled():
                        if first_error is None:
                            first_error = TaskCancelled()
                        continue
                    exc = task.exception()
                    if exc is not None and first_error is None:
                        first_error = exc
                if first_error is not None or (event is not None and event.is_set()):
                    break
        finally:
            if pending:
                for task in pending:
                    task.cancel()
                with contextlib.suppress(BaseException):
                    await asyncio.gather(*pending, return_exceptions=True)
        if event is not None and event.is_set() and first_error is None:
            first_error = TaskCancelled()
        if first_error is not None:
            if isinstance(first_error, TaskCancelled):
                raise TaskCancelled()
            raise first_error

    # ------------------------------------------------------------ demo flow

    async def _run_demo(self, task_id: str, event: asyncio.Event) -> None:
        groups = DEMO_GROUPS
        total_queries = len(groups)
        all_places = [place for group in groups for place in group["places"]]
        total_places = len(all_places)
        speed = self.demo_speed
        started = time.monotonic()
        target_seconds = 5.6 * speed  # 模拟 5–10 秒进度（按 speed 缩放，便于测试）

        db.update_task(
            task_id, total_queries=total_queries, done_queries=0, places_found=0,
            enriched_count=0, ai_done_count=0, progress=2, message="正在准备离线演示数据",
        )
        db.add_log(
            task_id,
            f"开始离线演示：{total_queries} 个搜索词，共 {total_places} 家虚构企业（完全离线，不访问网络）",
        )
        await self._sleep(0.35 * speed, event)

        done_queries = 0
        found = 0
        enriched = 0
        ai_done = 0

        # 阶段一：搜索（进度 5 → 30，单调递增）
        for qi, group in enumerate(groups):
            self._check_cancel(event)
            await self._sleep(0.35 * speed, event)
            query = group["query"]
            group_places = group["places"]
            n = max(1, len(group_places))
            db.add_log(task_id, f"搜索（演示）：{query} → 找到 {len(group_places)} 家企业")
            done_queries = qi + 1
            for pi in range(len(group_places)):
                self._check_cancel(event)
                progress = 5 + 25 * (qi + (pi + 1) / n) / total_queries
                db.update_task(
                    task_id,
                    done_queries=done_queries,
                    progress=round(progress, 1),
                    message=f"已搜索：{query}",
                )

        # 阶段二：模拟官网富化（进度 30 → 55）
        for idx, place in enumerate(all_places):
            self._check_cancel(event)
            await self._sleep(0.11 * speed, event)
            emails = place.get("emails") if isinstance(place.get("emails"), list) else []
            social_count = sum(1 for k in SOCIAL_KEYS if place.get(k))
            enriched += 1
            db.add_log(
                task_id,
                f"官网富化（演示）：{place['name']} → {len(emails)} 个邮箱，{social_count} 个社媒",
            )
            db.update_task(
                task_id,
                enriched_count=enriched,
                progress=round(30 + 25 * ((idx + 1) / total_places), 1),
                message=f"官网富化：{place['name']}",
            )

        # 阶段三：入库 + 预置 AI 分析（进度 55 → 100）
        for idx, place in enumerate(all_places):
            self._check_cancel(event)
            await self._sleep(0.15 * speed, event)
            inserted = db.insert_result(task_id, place)
            if inserted:
                found += 1
            ai_done += 1
            opps = place.get("ai_opportunities") if isinstance(place.get("ai_opportunities"), list) else []
            db.add_log(
                task_id,
                f"AI 分析（演示数据）：{place['name']} → {place.get('industry') or '未分类'}，{len(opps)} 条 AI 机会",
            )
            db.update_task(
                task_id,
                places_found=found,
                ai_done_count=ai_done,
                progress=round(55 + 45 * ((idx + 1) / total_places), 1),
                message=f"已分析：{place['name']}",
            )

        self._check_cancel(event)
        remaining = target_seconds - (time.monotonic() - started)
        await self._sleep(max(0.05 * speed, min(remaining, 2.0 * speed)), event)
        self._check_cancel(event)
        db.update_task(
            task_id,
            status="completed",
            progress=100,
            message=f"演示完成：{found} 家虚构企业已生成",
            error=None,
            finished_at=db.now_iso(),
            done_queries=total_queries,
            places_found=found,
            enriched_count=enriched,
            ai_done_count=ai_done,
        )
        final = db.get_task(task_id) or {}
        db.add_log(
            task_id,
            f"演示完成：共 {final.get('results_count', found)} 家企业，"
            f"{final.get('email_count', 0)} 家含邮箱（数据均为虚构示例）",
        )

    # ------------------------------------------------------------ live flow

    def _load_scraper_maps(self) -> tuple[Any, Any, Any]:
        try:
            from .scraper.maps import GoogleMapsScraper, ScraperBlocked, ScraperError
        except Exception as exc:
            raise RuntimeError(
                "抓取模块尚未就绪：无法导入 app/scraper/maps.py（请确认 scraper 模块已安装完整）。"
                f" 原因：{_safe_error(exc)}"
            ) from exc
        return GoogleMapsScraper, ScraperBlocked, ScraperError

    def _load_enrich(self) -> Any:
        try:
            from .scraper.enrich import enrich_company
        except Exception as exc:
            raise RuntimeError(f"无法导入 app/scraper/enrich.py：{_safe_error(exc)}") from exc
        return enrich_company

    async def _run_live(self, task_id: str, event: asyncio.Event, proxy: str | None) -> None:
        task = db.get_task(task_id) or {}
        params = task.get("params") if isinstance(task.get("params"), dict) else {}
        queries = [str(q).strip() for q in (params.get("queries") or []) if str(q).strip()]
        if not queries:
            raise RuntimeError("任务缺少有效的搜索词（queries 为空）")
        total_queries = len(queries)
        max_results = int(params.get("max_results") or 20)
        concurrency = max(1, min(12, int(params.get("concurrency") or 6)))
        enrich_enabled = bool(params.get("enrich", True))
        headless = bool(params.get("headless", True))
        hl = str(params.get("hl") or "en")
        gl = str(params.get("gl") or "")
        # 任务级内容语言；留空表示跟随全局界面语言设置。
        content_lang = str(params.get("lang") or "").strip()

        db.update_task(
            task_id, total_queries=total_queries, progress=2, message="正在启动浏览器抓取"
        )
        db.add_log(
            task_id,
            f"准备真实抓取：{total_queries} 个搜索词，每词最多 {max_results} 条，"
            f"官网富化：{'开启' if enrich_enabled else '关闭'}",
        )

        GoogleMapsScraper, ScraperBlocked, ScraperError = self._load_scraper_maps()

        def _log_cb(*args: Any, **kwargs: Any) -> None:
            level = kwargs.get("level")
            msg = ""
            if args:
                msg = str(args[0])
                if len(args) >= 2 and isinstance(args[1], str):
                    level = level or args[1]
            elif "message" in kwargs:
                msg = str(kwargs["message"])
            if not msg:
                return
            lvl = str(level or "info").lower()
            if lvl not in ("info", "warning", "error", "success"):
                lvl = "info"
            try:
                db.add_log(task_id, msg[:900], lvl)
            except Exception:
                pass

        def _check_cancel_cb() -> bool:
            if event.is_set():
                raise TaskCancelled()
            return False

        seen_keys: set[str] = set()
        places_found = 0
        done_queries = 0
        errors: list[str] = []
        blocked = False

        scraper = GoogleMapsScraper(
            log=_log_cb,
            check_cancel=_check_cancel_cb,
            headless=headless,
            proxy=proxy,
            hl=hl,
            gl=gl,
        )
        async with scraper:
            for qi, query in enumerate(queries):
                self._check_cancel(event)
                briefs: list[dict] = []
                last_exc: Exception | None = None
                for attempt in (1, 2):
                    self._check_cancel(event)
                    try:
                        briefs = list(await scraper.search_briefs(query, max_results) or [])
                        self._check_cancel(event)
                        last_exc = None
                        break
                    except TaskCancelled:
                        raise
                    except Exception as exc:
                        self._check_cancel(event)
                        last_exc = exc
                        is_blocked = isinstance(exc, ScraperBlocked) or "blocked" in type(exc).__name__.lower()
                        db.add_log(
                            task_id,
                            f"搜索失败（第 {attempt}/2 次）：{query} → {_safe_error(exc)}",
                            "warning",
                        )
                        if is_blocked:
                            break
                        if attempt == 1:
                            await self._sleep(1.2, event)
                if last_exc is not None:
                    errors.append(f"{query}: {_safe_error(last_exc)}")
                    if isinstance(last_exc, ScraperBlocked) or "blocked" in type(last_exc).__name__.lower():
                        blocked = True
                        done_queries = qi + 1
                        db.update_task(
                            task_id, done_queries=done_queries,
                            progress=round(5 + 45 * ((qi + 1) / total_queries), 1),
                            message="检测到 Google 拦截，提前结束搜索",
                        )
                        break
                    done_queries = qi + 1
                    db.update_task(
                        task_id,
                        done_queries=done_queries,
                        progress=round(5 + 45 * (done_queries / total_queries), 1),
                        message=f"搜索失败，继续下一个：{query}",
                    )
                    continue

                db.add_log(task_id, f"搜索完成：{query} → {len(briefs)} 条列表结果")
                db.update_task(
                    task_id,
                    progress=round(5 + 45 * ((qi + 0.3) / total_queries), 1),
                    message=f"正在抓取详情：{query}",
                )
                for bi, brief in enumerate(briefs):
                    self._check_cancel(event)
                    brief = brief if isinstance(brief, dict) else {}
                    key = str(brief.get("place_key") or "").strip()
                    name = str(brief.get("name") or "").strip()
                    if not key:
                        key = re.sub(r"\s+", "-", name.lower())[:80] or f"place-{qi}-{bi}"
                    if key in seen_keys:
                        continue
                    # 在 fetch 之前先记录原始 key，避免同一地点被重复抓取
                    seen_keys.add(key)
                    place: Any = None
                    try:
                        place = await scraper.fetch_place(brief, query)
                        self._check_cancel(event)
                    except TaskCancelled:
                        raise
                    except Exception as exc:
                        self._check_cancel(event)
                        db.add_log(
                            task_id,
                            f"详情抓取失败，使用列表信息兜底：{name or key} → {_safe_error(exc)}",
                            "warning",
                        )
                    if not isinstance(place, dict):
                        try:
                            place = scraper.fallback_place(brief, query)
                        except Exception:
                            place = None
                    if not isinstance(place, dict):
                        place = {
                            "place_key": key,
                            "name": name,
                            "maps_url": brief.get("href") or "",
                        }
                    normalized = normalize_scraped_place(place, brief, key, query)
                    seen_keys.add(normalized["place_key"])
                    if db.insert_result(task_id, normalized):
                        places_found += 1
                        db.update_task(task_id, places_found=places_found)
                        db.add_log(
                            task_id,
                            f"详情入库：{normalized['name'] or normalized['place_key']}"
                            f"（{normalized.get('category') or '未分类'}）",
                        )
                    frac = (qi + 0.3 + 0.7 * ((bi + 1) / max(1, len(briefs)))) / total_queries
                    db.update_task(
                        task_id,
                        progress=round(5 + 45 * frac, 1),
                        message=f"正在抓取详情：{normalized['name'] or query}",
                    )
                done_queries = qi + 1
                db.update_task(
                    task_id,
                    done_queries=done_queries,
                    progress=round(5 + 45 * (done_queries / total_queries), 1),
                    message=f"已完成搜索：{query}（{places_found} 家）",
                )

        self._check_cancel(event)
        if places_found == 0:
            if blocked:
                detail = "Google 返回验证码或异常流量拦截（ScraperBlocked）"
            elif errors:
                detail = "；".join(errors[:3])
            else:
                detail = "搜索词未返回任何企业结果"
            raise RuntimeError(
                "未能抓取到任何企业：可能原因包括本机网络无法访问 Google、代理不可用或配置错误、"
                f"被 Google 限流/验证码拦截，或关键词过于冷门。详情：{detail}"
            )

        # ---------------- 官网富化
        enriched_count = 0
        results = db.get_results(task_id)
        if enrich_enabled and results:
            try:
                enrich_fn = self._load_enrich()
            except Exception as exc:
                db.add_log(task_id, "官网富化模块不可用，跳过官网富化：" + _safe_error(exc), "warning")
                enrich_fn = None
            if enrich_fn is not None:
                targets = [r for r in results if str(r.get("website") or "").strip()]
                total_targets = len(targets)
                self._check_cancel(event)
                db.add_log(
                    task_id,
                    f"开始官网富化：{total_targets} 家企业有官网（并发 {concurrency}）",
                )
                db.update_task(task_id, progress=50, message="正在从官网提取邮箱与社媒")
                enrich_skipped = False
                if total_targets:
                    sem = asyncio.Semaphore(concurrency)
                    processed = 0

                    async def _enrich_one(client: httpx.AsyncClient, result: dict) -> None:
                        nonlocal enriched_count, processed
                        self._check_cancel(event)
                        async with sem:
                            self._check_cancel(event)
                            data: Any = None
                            try:
                                data = await enrich_fn(client, result)
                            except TaskCancelled:
                                raise
                            except Exception as exc:
                                self._check_cancel(event)
                                db.add_log(
                                    task_id,
                                    f"官网富化失败：{result.get('name')} → {_safe_error(exc)}",
                                    "warning",
                                )
                            # 取消后不得再写库/更新进度
                            self._check_cancel(event)
                            processed += 1
                            if isinstance(data, dict):
                                self._apply_enrichment(task_id, result, data)
                                emails = data.get("emails") if isinstance(data.get("emails"), list) else []
                                socials = data.get("socials") if isinstance(data.get("socials"), dict) else {}
                                social_n = sum(1 for k in SOCIAL_KEYS if socials.get(k))
                                status = str(data.get("fetch_status") or "ok")
                                if status == "ok" or emails or social_n:
                                    enriched_count += 1
                                db.add_log(
                                    task_id,
                                    f"官网富化：{result.get('name')} → {len(emails)} 个邮箱，"
                                    f"{social_n} 个社媒（{status}）",
                                )
                            self._check_cancel(event)
                            db.update_task(
                                task_id,
                                enriched_count=enriched_count,
                                progress=round(50 + 23 * (processed / max(1, total_targets)), 1),
                                message=f"官网富化中：{processed}/{total_targets}",
                            )

                    client_kwargs: dict[str, Any] = {
                        "timeout": httpx.Timeout(15.0, connect=8.0),
                        "follow_redirects": True,
                        "headers": {
                            "User-Agent": (
                                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                                "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
                            )
                        },
                    }
                    client: httpx.AsyncClient | None = None
                    try:
                        if proxy:
                            client_kwargs["proxy"] = normalize_httpx_proxy(proxy)
                        client = httpx.AsyncClient(**client_kwargs)
                        await client.__aenter__()
                    except TaskCancelled:
                        raise
                    except Exception as exc:
                        if client is not None:
                            with contextlib.suppress(Exception):
                                await client.__aexit__(None, None, None)
                            client = None
                        self._check_cancel(event)
                        enrich_skipped = True
                        detail = _scrub_proxy_text(_safe_error(exc), proxy)
                        msg = f"官网富化初始化失败（{detail}），已跳过富化，继续 AI 分析"
                        logger.warning("Task %s: %s", task_id, msg)
                        db.add_log(task_id, msg, "warning")
                    if client is not None:
                        try:
                            batch_size = max(1, concurrency * 2)
                            for i in range(0, len(targets), batch_size):
                                self._check_cancel(event)
                                batch = targets[i : i + batch_size]
                                await self._run_batch([_enrich_one(client, r) for r in batch], event)
                        finally:
                            with contextlib.suppress(Exception):
                                await client.__aexit__(None, None, None)
                self._check_cancel(event)
                if enrich_skipped:
                    db.update_task(
                        task_id, enriched_count=enriched_count, progress=73,
                        message="官网富化已跳过，继续 AI 分析",
                    )
                else:
                    db.update_task(
                        task_id, enriched_count=enriched_count, progress=73,
                        message=f"官网富化完成：{enriched_count} 家",
                    )

        # ---------------- AI 分析
        self._check_cancel(event)
        results = db.get_results(task_id)
        total_ai = len(results)
        ai_done_count = 0
        settings = load_settings()
        use_llm = llm_configured(settings)
        # 内容语言：任务级优先，其次全局界面语言，最后中文。
        analysis_lang = content_lang or str(settings.get("ui_language") or "") or "zh-CN"
        db.update_task(
            task_id,
            progress=75,
            message="正在进行 AI 分析" + ("" if use_llm else "（本地规则）"),
        )
        db.add_log(
            task_id,
            f"开始 AI 分析：{total_ai} 家企业，引擎：{engine_label(settings)}",
        )
        if total_ai:
            sem_ai = asyncio.Semaphore(4)
            processed_ai = 0

            async def _analyze_one(result: dict) -> None:
                nonlocal ai_done_count, processed_ai
                self._check_cancel(event)
                async with sem_ai:
                    self._check_cancel(event)
                    place = dict(result)
                    try:
                        analysis = await analyze_company(place, settings, analysis_lang)
                    except TaskCancelled:
                        raise
                    except Exception as exc:
                        self._check_cancel(event)
                        db.add_log(
                            task_id,
                            f"AI 分析异常，改用本地规则：{result.get('name')} → {_safe_error(exc)}",
                            "warning",
                        )
                        analysis = analyze_company_heuristic(place, analysis_lang)
                    # 取消后不得再写库/更新进度
                    self._check_cancel(event)
                    fields = {
                        k: analysis.get(k)
                        for k in ("industry", "description", "positioning", "ai_opportunities", "analyzed_by")
                    }
                    if not fields.get("analyzed_by"):
                        fields["analyzed_by"] = ANALYZED_HEURISTIC
                    fields["extra"] = {
                        **result["extra"],
                        "outreach": outreach_for({**place, **fields}, analysis.get("outreach")),
                    }
                    db.update_result(task_id, result["place_key"], fields)
                    ai_done_count += 1
                    processed_ai += 1
                    if use_llm and fields.get("analyzed_by") == ANALYZED_HEURISTIC:
                        db.add_log(
                            task_id,
                            f"AI 大模型分析失败，已回退本地规则：{result.get('name')}"
                            "（请检查模型设置、访问权限与网络连接）",
                            "warning",
                        )
                    db.add_log(
                        task_id,
                        f"AI 分析：{result.get('name')} → {fields.get('industry') or '未分类'}"
                        f"（{fields.get('analyzed_by')}）",
                    )
                    db.update_task(
                        task_id,
                        ai_done_count=ai_done_count,
                        progress=round(75 + 23 * (processed_ai / max(1, total_ai)), 1),
                        message=f"AI 分析中：{processed_ai}/{total_ai}",
                    )

            batch_size = 8 if use_llm else 24
            for i in range(0, total_ai, batch_size):
                self._check_cancel(event)
                batch = results[i : i + batch_size]
                await self._run_batch([_analyze_one(r) for r in batch], event)

        # ---------------- 完成
        self._check_cancel(event)
        db.update_task(
            task_id,
            status="completed",
            progress=100,
            message="分析完成",
            error=None,
            finished_at=db.now_iso(),
            done_queries=done_queries,
            places_found=places_found,
            enriched_count=enriched_count,
            ai_done_count=ai_done_count,
        )
        final = db.get_task(task_id) or {}
        summary = f"完成：{final.get('results_count', 0)} 家企业，{final.get('email_count', 0)} 家含邮箱"
        if blocked:
            summary = (
                f"部分完成：被 Google 拦截，提前结束（{done_queries}/{total_queries} 个搜索词）；{summary}"
            )
        db.update_task(task_id, message=summary)
        db.add_log(
            task_id,
            f"任务完成：{final.get('results_count', 0)} 家企业，{final.get('email_count', 0)} 家含邮箱，"
            f"AI 分析 {ai_done_count} 家",
        )

    def _apply_enrichment(self, task_id: str, result: dict, data: dict) -> None:
        emails: list[str] = []
        existing = result.get("emails") if isinstance(result.get("emails"), list) else []
        incoming = data.get("emails") if isinstance(data.get("emails"), list) else []
        for email in list(existing) + list(incoming):
            email = str(email or "").strip()
            if email and email not in emails:
                emails.append(email)
        socials = data.get("socials") if isinstance(data.get("socials"), dict) else {}
        fields: dict[str, Any] = {"emails": emails[:5]}
        for key in SOCIAL_KEYS:
            val = str(socials.get(key) or "").strip()
            if val:
                fields[key] = val
        extra = dict(result.get("extra") or {}) if isinstance(result.get("extra"), dict) else {}
        for key in ("website_title", "website_description", "fetch_status", "contact_pages"):
            if key in data:
                extra[key] = data.get(key)
        fields["extra"] = extra
        db.update_result(task_id, result["place_key"], fields)
