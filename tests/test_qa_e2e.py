"""QA 独立验收：真实进程端到端（run.py + 临时 MAPS_DATA_DIR + 随机端口）。

覆盖：首次启动空库、健康检查、离线演示全流程、结果分页/搜索、CSV/XLSX/JSON 导出、
输入校验与错误路径、设置/Key 安全与本地 Mock LLM 连接测试、代理密码打码、取消/删除/并发隔离、
以及可选的 Playwright 真实浏览器 UI 冒烟。
"""
from __future__ import annotations

import csv
import io
import json
import re
import sqlite3
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from openpyxl import load_workbook

from app import demo_data
from qa_e2e_helpers import AppServer, scan_dir_for_bytes, wait_task, wait_until

EXPECTED_HEADERS = [
    "公司名称", "行业", "Google Maps 类目", "公司介绍", "公司定位", "AI 可解决的问题",
    "电话", "邮箱", "网址", "Facebook", "Instagram", "LinkedIn", "X (Twitter)",
    "TikTok", "YouTube", "地址", "评分", "评论数", "价格区间", "营业时间", "纬度",
    "经度", "Plus Code", "Google Maps 链接", "来源搜索词", "数据来源", "分析方式", "抓取时间",
]

TASK_KEYS = {
    "id", "title", "mode", "status", "progress", "message", "error", "params",
    "total_queries", "done_queries", "places_found", "enriched_count", "ai_done_count",
    "results_count", "email_count", "created_at", "started_at", "finished_at",
}

RESULT_KEYS = {
    "place_key", "name", "category", "industry", "description", "positioning",
    "ai_opportunities", "phone", "website", "emails", "facebook", "instagram",
    "linkedin", "twitter", "youtube", "tiktok", "address", "rating", "reviews",
    "price", "hours", "latitude", "longitude", "plus_code", "maps_url",
    "source_query", "is_demo", "analyzed_by", "extra", "created_at", "id", "task_id",
}

LOG_KEYS = {"id", "ts", "level", "message"}
HEALTH_KEYS = {"app", "version", "google_reachable", "google_proxy_reachable",
               "llm_configured", "llm_model", "llm_engine_label"}
SETTINGS_KEYS = {"base_url", "model", "api_key_masked", "configured", "engine_label", "ui_language"}

DEMO_QUERIES = [
    "coffee shops in Berlin, Germany",
    "dental clinics in Sydney, Australia",
    "plumbing services in Austin, Texas, USA",
]
DEFAULT_BASE_URL = "http://10.210.33.99:8000/v1"
DEFAULT_MODEL = "deepseek-v4.1-flash"
DEMO_ANALYZED_BY = "演示数据（预置 AI 分析）"


# ---------------------------------------------------------------------------
# fixtures / helpers
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def server():
    srv = AppServer()
    srv.start()
    try:
        yield srv
    finally:
        srv.cleanup()


@pytest.fixture(scope="module")
def client(server):
    c = server.client()
    try:
        yield c
    finally:
        c.close()


@pytest.fixture(scope="module")
def ctx():
    return {}


def _all_tasks(client) -> list[dict]:
    r = client.get("/api/tasks")
    assert r.status_code == 200
    return r.json()["tasks"]


def _task(client, tid: str) -> dict:
    r = client.get(f"/api/tasks/{tid}")
    r.raise_for_status()
    return r.json()


def _create_demo(client) -> dict:
    r = client.post("/api/tasks", json={"demo": True})
    assert r.status_code == 201, r.text
    return r.json()


def _completed_demo_task(client, ctx=None) -> dict:
    if ctx and ctx.get("demo_task_id"):
        tid = ctx["demo_task_id"]
        r = client.get(f"/api/tasks/{tid}")
        if r.status_code == 200:
            t = r.json()
            if t["status"] == "completed" and t["results_count"] == 12:
                return t
    for t in _all_tasks(client):
        if t["mode"] == "demo" and t["status"] == "completed" and t["results_count"] == 12:
            return t
    demo = wait_task(client, _create_demo(client)["id"])
    assert demo["status"] == "completed" and demo["results_count"] == 12
    return demo


def _db_counts(server: AppServer, task_id: str) -> tuple[int, int, int]:
    db_path = server.data_dir / "app.db"
    with sqlite3.connect(str(db_path), timeout=10) as conn:
        tasks = conn.execute("SELECT COUNT(*) FROM tasks WHERE id=?", (task_id,)).fetchone()[0]
        results = conn.execute("SELECT COUNT(*) FROM results WHERE task_id=?", (task_id,)).fetchone()[0]
        logs = conn.execute("SELECT COUNT(*) FROM logs WHERE task_id=?", (task_id,)).fetchone()[0]
    return int(tasks), int(results), int(logs)


def _searched_text(it: dict) -> str:
    return " ".join([
        it["name"], it["industry"], it["category"], it["address"], it["phone"],
        "; ".join(it["emails"]), it["website"], it["positioning"],
    ]).lower()


# ---------------------------------------------------------------------------
# 01 empty start / health / static
# ---------------------------------------------------------------------------
def test_01_empty_start_health_and_static(client):
    # / 与静态资源
    r = client.get("/")
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    assert "MapsLead AI" in r.text
    assert "/static/app.js" in r.text
    r = client.get("/static/app.js")
    assert r.status_code == 200 and len(r.content) > 10_000
    # Windows 注册表可能把 .js 映射为 text/plain；后端已显式修正为 JavaScript MIME
    assert "javascript" in r.headers["content-type"].lower(), r.headers["content-type"]
    assert b"use strict" in r.content[:4000]
    r = client.get("/static/styles.css")
    assert r.status_code == 200 and len(r.content) > 1_000
    assert "text/css" in r.headers["content-type"].lower(), r.headers["content-type"]
    assert client.get("/static/no-such-file.js").status_code == 404

    # 子进程中直连和代理探测均模拟为不可达。
    t0 = time.monotonic()
    h = client.get("/api/health")
    first_ms = (time.monotonic() - t0) * 1000
    assert h.status_code == 200, h.text
    hd = h.json()
    assert set(hd) == HEALTH_KEYS
    assert hd["app"] == "MapsLead AI"
    assert isinstance(hd["version"], str) and hd["version"].strip()
    assert hd["google_reachable"] is False
    assert hd["google_proxy_reachable"] is False
    assert hd["llm_configured"] is True
    assert hd["llm_model"] == DEFAULT_MODEL
    assert hd["llm_engine_label"] == f"AI 大模型 · {DEFAULT_MODEL}"
    assert "api_key" not in json.dumps(hd)
    t1 = time.monotonic()
    h2 = client.get("/api/health")
    second_ms = (time.monotonic() - t1) * 1000
    assert h2.status_code == 200 and h2.json() == hd
    assert second_ms < 1000.0, f"health 缓存失效？second={second_ms:.0f}ms first={first_ms:.0f}ms"

    assert _all_tasks(client) == []


# ---------------------------------------------------------------------------
# 02 demo task: progress -> logs -> results -> pagination -> search
# ---------------------------------------------------------------------------
def test_02_demo_task_full_flow(client, ctx):
    started = time.monotonic()
    created = _create_demo(client)
    assert set(created) == TASK_KEYS
    assert created["mode"] == "demo"
    assert created["status"] in ("queued", "running")
    assert created["params"]["demo"] is True
    assert not created["params"].get("seeded")
    assert created["params"]["queries"] == DEMO_QUERIES
    assert created["params"]["max_results"] == 4
    assert created["params"]["enrich"] is True
    assert not created["params"].get("proxy")
    tid = created["id"]
    ctx["demo_task_id"] = tid

    samples: list[tuple] = []

    def on_sample(t: dict) -> None:
        key = (t["status"], t["progress"], t["results_count"])
        if not samples or samples[-1] != key:
            samples.append(key)

    final = wait_task(client, tid, timeout=40.0, interval=0.06, on_sample=on_sample)
    elapsed = time.monotonic() - started
    assert final["status"] == "completed", final
    # 默认速度约 5.6s，契约要求约 5–15 秒（留出机器抖动余量）
    assert 3.5 <= elapsed <= 25.0, f"demo task elapsed {elapsed:.2f}s"
    assert final["progress"] == 100
    assert final["results_count"] == 12 and final["email_count"] == 12
    assert final["places_found"] == 12 and final["enriched_count"] == 12 and final["ai_done_count"] == 12
    assert final["total_queries"] == 3 and final["done_queries"] == 3
    assert final["error"] is None
    assert final["started_at"] and final["finished_at"]
    assert final["finished_at"] >= final["started_at"]
    assert "完成" in final["message"] and "12" in final["message"]

    # 运行期间确实观察到进度推进与结果逐步入库（非瞬间完成）
    running_progress = [p for s, p, _ in samples if s == "running"]
    running_counts = [c for s, _, c in samples if s == "running"]
    assert running_progress, f"未观察到 running 状态样本: {samples}"
    assert any(0 < p < 100 for p in running_progress), running_progress[:10]
    assert any(0 < c < 12 for c in running_counts), f"未观察到中间结果数: {sorted(set(running_counts))}"
    # BUG-02 回归：轮询到的进度必须单调不减（搜索 5→30、富化 30→55、AI 55→100）
    all_progress = [p for _, p, _ in samples]
    backwards = [(a, b) for a, b in zip(all_progress, all_progress[1:]) if b < a]
    assert not backwards, f"demo 进度出现回退 {backwards[:8]}；完整序列={all_progress}"
    assert final["progress"] == 100 and final["progress"] == max(all_progress) >= max(running_progress)

    # 日志
    logs_resp = client.get(f"/api/tasks/{tid}/logs")
    assert logs_resp.status_code == 200
    logs = logs_resp.json()["logs"]
    assert len(logs) >= 10, len(logs)
    ids = [entry["id"] for entry in logs]
    assert ids == sorted(ids) and len(set(ids)) == len(ids)
    for entry in logs:
        assert set(entry) == LOG_KEYS
        assert isinstance(entry["id"], int)
        assert isinstance(entry["ts"], str) and entry["ts"]
        assert entry["level"] in ("info", "warning", "error", "success", "debug")
        assert isinstance(entry["message"], str) and entry["message"].strip()
    joined_logs = "\n".join(e["message"] for e in logs)
    assert "官网富化" in joined_logs and "AI 分析" in joined_logs
    assert "演示完成" in logs[-1]["message"] and "12" in logs[-1]["message"]
    last5 = client.get(f"/api/tasks/{tid}/logs?limit=5").json()["logs"]
    assert len(last5) == 5 and [e["id"] for e in last5] == ids[-5:]
    assert client.get(f"/api/tasks/{tid}/logs?limit=0").status_code == 422
    assert client.get(f"/api/tasks/{tid}/logs?limit=2001").status_code == 422
    assert client.get(f"/api/tasks/{tid}/logs?limit=abc").status_code == 422

    # 结果
    payload = client.get(f"/api/tasks/{tid}/results?limit=50&offset=0").json()
    assert set(payload) == {"items", "total", "limit", "offset"}
    assert payload["total"] == 12 and payload["limit"] == 50 and payload["offset"] == 0
    items = payload["items"]
    assert len(items) == 12
    demo_places = demo_data.all_demo_places()
    assert {it["name"] for it in items} == {p["name"] for p in demo_places}
    assert {it["place_key"] for it in items} == {p["place_key"] for p in demo_places}
    for it in items:
        assert set(it) == RESULT_KEYS
        assert isinstance(it["id"], int) and it["task_id"] == tid
        for key in (
            "place_key", "name", "category", "industry", "description", "positioning",
            "phone", "website", "address", "price", "plus_code", "maps_url",
            "source_query", "analyzed_by", "created_at",
        ):
            assert isinstance(it[key], str) and it[key].strip(), (it["name"], key)
        assert isinstance(it["emails"], list) and it["emails"]
        assert all(isinstance(e, str) and "@" in e for e in it["emails"])
        assert isinstance(it["ai_opportunities"], list) and 3 <= len(it["ai_opportunities"]) <= 4
        assert all(isinstance(o, str) and o.strip() for o in it["ai_opportunities"])
        assert isinstance(it["hours"], dict) and len(it["hours"]) >= 1
        assert isinstance(it["extra"], dict)
        assert isinstance(it["rating"], float) and 3.0 <= it["rating"] <= 5.0
        assert isinstance(it["reviews"], int) and it["reviews"] > 0
        assert isinstance(it["latitude"], float) and -90.0 <= it["latitude"] <= 90.0
        assert isinstance(it["longitude"], float) and -180.0 <= it["longitude"] <= 180.0
        assert it["is_demo"] == 1
        assert it["analyzed_by"] == DEMO_ANALYZED_BY
        assert it["source_query"] in DEMO_QUERIES
        assert it["phone"].startswith("+")
        assert it["website"].startswith("http")
        assert it["maps_url"].startswith("https://www.google.com/maps")
        socials = [it[k] for k in ("facebook", "instagram", "linkedin", "twitter", "youtube", "tiktok") if it[k]]
        assert len(socials) >= 2, it["name"]

    # 分页 limit/offset
    full_ids = [it["id"] for it in items]
    p1 = client.get(f"/api/tasks/{tid}/results?limit=5&offset=0").json()
    p2 = client.get(f"/api/tasks/{tid}/results?limit=5&offset=5").json()
    p3 = client.get(f"/api/tasks/{tid}/results?limit=5&offset=10").json()
    p4 = client.get(f"/api/tasks/{tid}/results?limit=5&offset=12").json()
    assert p1["total"] == p2["total"] == p3["total"] == p4["total"] == 12
    assert len(p1["items"]) == 5 and len(p2["items"]) == 5 and len(p3["items"]) == 2
    assert p4["items"] == [] and p4["offset"] == 12
    assert [i["id"] for i in p1["items"] + p2["items"] + p3["items"]] == full_ids
    one = client.get(f"/api/tasks/{tid}/results?limit=1&offset=11").json()
    assert one["total"] == 12 and len(one["items"]) == 1 and one["items"][0]["id"] == full_ids[11]
    assert client.get(f"/api/tasks/{tid}/results?limit=0").status_code == 422
    assert client.get(f"/api/tasks/{tid}/results?limit=501").status_code == 422
    assert client.get(f"/api/tasks/{tid}/results?offset=-1").status_code == 422

    # 搜索：按名称 / 城市 / 行业 / 邮箱 / 电话（大小写不敏感，字段与结果一致）
    for q in ("berlin", "sydney", "austin", "nordhain", "coffee", "咖啡", "hello@", "5550142"):
        body = client.get(f"/api/tasks/{tid}/results", params={"q": q, "limit": 50}).json()
        expected_names = [it["name"] for it in items if q.lower() in _searched_text(it)]
        assert body["total"] == len(expected_names), (q, body["total"], expected_names)
        assert [i["name"] for i in body["items"]] == expected_names, q
        assert body["total"] >= 1, q
    berlin_names = [it["name"] for it in items if "berlin" in _searched_text(it)]
    assert len(berlin_names) == 4
    combo = client.get(f"/api/tasks/{tid}/results", params={"q": "berlin", "limit": 2, "offset": 2}).json()
    assert combo["total"] == 4 and [i["name"] for i in combo["items"]] == berlin_names[2:4]
    # 无匹配 / 引号 / SQL 注入样式输入：200 且空结果，不报错、不影响数据
    for q in ("zzz-no-such-company-999", "O'Brien", "'; DROP TABLE results;--", "%_'"):
        r = client.get(f"/api/tasks/{tid}/results", params={"q": q})
        assert r.status_code == 200, (q, r.status_code, r.text)
        body = r.json()
        assert body["total"] == 0 and body["items"] == [], (q, body["total"])
    # LIKE 通配符按字面匹配：演示数据不含 % 或 _，未转义时 q=% / q=_ 会匹配全部 12 条
    for wildcard in ("%", "_", "%%", "__", "\\"):
        r = client.get(f"/api/tasks/{tid}/results", params={"q": wildcard, "limit": 50})
        assert r.status_code == 200, (wildcard, r.status_code, r.text)
        body = r.json()
        assert body["total"] == 0 and body["items"] == [], (wildcard, body["total"])
    assert client.get(f"/api/tasks/{tid}/results?limit=50").json()["total"] == 12


# ---------------------------------------------------------------------------
# 03 exports
# ---------------------------------------------------------------------------
def test_03_exports_csv_xlsx_json(client, ctx):
    task = _completed_demo_task(client, ctx)
    tid = task["id"]
    demo_places = demo_data.all_demo_places()
    by_name = {p["name"]: p for p in demo_places}

    # ---- CSV
    r = client.get(f"/api/tasks/{tid}/export?format=csv")
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/csv")
    cd = r.headers["content-disposition"]
    assert cd.startswith("attachment;") and f'filename="mapslead_{tid}.csv"' in cd
    raw = r.content
    assert raw.startswith(b"\xef\xbb\xbf")
    rows = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"))))
    assert len(rows) == 13, len(rows)
    assert all(len(row) == 28 for row in rows)
    assert rows[0] == EXPECTED_HEADERS
    idx = {h: i for i, h in enumerate(rows[0])}
    for row in rows[1:]:
        assert row[idx["公司名称"]] in by_name
        assert row[idx["行业"]] and row[idx["Google Maps 类目"]] and row[idx["公司介绍"]] and row[idx["公司定位"]]
        opp = row[idx["AI 可解决的问题"]]
        assert opp.startswith("1. ") and "\n2. " in opp and "\n3. " in opp and "\n5. " not in opp
        assert row[idx["电话"]] == by_name[row[idx["公司名称"]]]["phone"]
        assert row[idx["电话"]].startswith("+") and not row[idx["电话"]].startswith("'")
        assert "@" in row[idx["邮箱"]]
        assert row[idx["网址"]].startswith("http")
        assert row[idx["地址"]] and row[idx["Plus Code"]]
        assert row[idx["Google Maps 链接"]].startswith("https://www.google.com/maps")
        assert row[idx["来源搜索词"]] in DEMO_QUERIES
        assert "Monday: " in row[idx["营业时间"]] and "Sunday: " in row[idx["营业时间"]]
        assert row[idx["评分"]] and row[idx["评论数"]].isdigit()
        assert row[idx["纬度"]] and row[idx["经度"]]
        assert row[idx["数据来源"]] == "演示数据（虚构示例）"
        assert row[idx["分析方式"]] == DEMO_ANALYZED_BY
        assert re.match(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$", row[idx["抓取时间"]]), row[idx["抓取时间"]]

    # ---- XLSX
    r = client.get(f"/api/tasks/{tid}/export?format=xlsx")
    assert r.status_code == 200, r.text
    assert "spreadsheetml" in r.headers["content-type"]
    cd = r.headers["content-disposition"]
    assert cd.startswith("attachment;") and f'filename="mapslead_{tid}.xlsx"' in cd
    with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
        assert "xl/workbook.xml" in zf.namelist()
        for name in zf.namelist():
            if name.startswith("xl/worksheets/sheet") and name.endswith(".xml"):
                xml = zf.read(name)
                assert b"<f>" not in xml and not re.search(rb"<f[\s>/]", xml), f"{name} contains formulas"
    wb = load_workbook(io.BytesIO(r.content))
    ws = wb.active
    assert ws.max_row == 13 and ws.max_column == 28
    assert [ws.cell(row=1, column=c).value for c in range(1, 29)] == EXPECTED_HEADERS
    assert ws.freeze_panes == "A2"
    assert ws.auto_filter.ref == "A1:AB13"
    for row in ws.iter_rows():
        for cell in row:
            assert cell.data_type != "f", (cell.coordinate, cell.value)
    hcol = {h: i + 1 for i, h in enumerate(EXPECTED_HEADERS)}
    first_name = ws.cell(row=2, column=hcol["公司名称"]).value
    assert first_name in by_name
    assert ws.cell(row=2, column=hcol["电话"]).value == by_name[first_name]["phone"]
    assert ws.cell(row=2, column=hcol["电话"]).data_type == "s"
    assert isinstance(ws.cell(row=2, column=hcol["评分"]).value, float)
    assert isinstance(ws.cell(row=2, column=hcol["评论数"]).value, int)
    assert isinstance(ws.cell(row=2, column=hcol["纬度"]).value, float)
    assert isinstance(ws.cell(row=2, column=hcol["经度"]).value, float)
    assert ws.cell(row=2, column=hcol["评分"]).number_format == "0.0"
    opp_cell = ws.cell(row=2, column=hcol["AI 可解决的问题"]).value
    assert opp_cell.startswith("1. ") and "\n2. " in opp_cell
    assert ws.cell(row=2, column=hcol["数据来源"]).value == "演示数据（虚构示例）"
    assert ws.cell(row=2, column=hcol["分析方式"]).value == DEMO_ANALYZED_BY
    assert ws.cell(row=2, column=hcol["邮箱"]).value and "@" in ws.cell(row=2, column=hcol["邮箱"]).value
    hours_cell = ws.cell(row=2, column=hcol["营业时间"]).value
    assert "Monday: " in hours_cell and "; " in hours_cell

    # ---- JSON
    r = client.get(f"/api/tasks/{tid}/export?format=json")
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("application/json")
    cd = r.headers["content-disposition"]
    assert cd.startswith("attachment;") and f'filename="mapslead_{tid}.json"' in cd
    data = json.loads(r.content.decode("utf-8"))
    assert isinstance(data, list) and len(data) == 12
    for item in data:
        assert item["name"] in by_name
        assert isinstance(item["emails"], list) and item["emails"]
        assert isinstance(item["ai_opportunities"], list) and 3 <= len(item["ai_opportunities"]) <= 4
        assert isinstance(item["hours"], dict) and isinstance(item["extra"], dict)
        assert item["is_demo"] == 1 and item["analyzed_by"] == DEMO_ANALYZED_BY
        assert isinstance(item["rating"], float) and isinstance(item["reviews"], int)
        assert item["phone"].startswith("+")

    # ---- 默认 format 与不支持格式
    assert client.get(f"/api/tasks/{tid}/export").status_code == 200
    for bad in ("pdf", "xml", "txt", "csv2", ""):
        er = client.get(f"/api/tasks/{tid}/export", params={"format": bad})
        assert er.status_code == 400, (bad, er.status_code, er.text)
        assert isinstance(er.json().get("detail"), str) and er.json()["detail"]


# ---------------------------------------------------------------------------
# 04 unknown task endpoints
# ---------------------------------------------------------------------------
def test_04_unknown_task_endpoints_404(client):
    fake = "qa-no-such-task-xyz"
    assert client.get(f"/api/tasks/{fake}").status_code == 404
    assert client.get(f"/api/tasks/{fake}/results").status_code == 404
    assert client.get(f"/api/tasks/{fake}/logs").status_code == 404
    assert client.post(f"/api/tasks/{fake}/cancel").status_code == 404
    assert client.delete(f"/api/tasks/{fake}").status_code == 404
    for fmt in ("csv", "xlsx", "json", "pdf"):
        assert client.get(f"/api/tasks/{fake}/export?format={fmt}").status_code == 404, fmt


# ---------------------------------------------------------------------------
# 05 input validation + live fast-fail error paths + proxy masking
# ---------------------------------------------------------------------------
def test_05_validation_live_error_paths_and_proxy_masking(client, server):
    before = len(_all_tasks(client))

    # 无有效查询且非 demo -> 400
    for body in (
        {},
        {"demo": False},
        {"keywords": [], "locations": [], "queries": []},
        {"keywords": ["", "   "], "locations": ["Berlin"]},
        {"queries": ["", "\t", "  "]},
        {"demo": False, "keywords": ["  "], "locations": ["  "]},
    ):
        r = client.post("/api/tasks", json=body)
        assert r.status_code == 400, (body, r.status_code, r.text)
        detail = r.json().get("detail")
        assert isinstance(detail, str) and "搜索词" in detail

    # 参数越界 -> 422，不创建任务
    base = {"queries": ["coffee shops in Berlin"]}
    for patch in (
        {"max_results": 0}, {"max_results": 301}, {"max_results": "abc"},
        {"concurrency": 0}, {"concurrency": 13},
    ):
        r = client.post("/api/tasks", json={**base, **patch})
        assert r.status_code == 422, (patch, r.status_code, r.text)
    assert len(_all_tasks(client)) == before

    # 使用不支持的 SOCKS 认证代理：构造阶段即失败（不启动浏览器、不访问外网）
    secret1 = "TopSecretLivePw654"
    proxy1 = f"socks5://bob:{secret1}@127.0.0.1:1080"

    # 无效/重复查询清洗 + 边界 max_results/concurrency
    r = client.post("/api/tasks", json={
        "queries": ["  coffee shops in Berlin  ", "Coffee Shops In Berlin", "", "   ", "dentist in Sydney"],
        "proxy": proxy1,
        "max_results": 300,
        "concurrency": 12,
    })
    assert r.status_code == 201, r.text
    assert secret1 not in r.text
    assert "api_key" not in r.text
    created = r.json()
    assert set(created) == TASK_KEYS
    assert created["mode"] == "live"
    assert created["params"]["queries"] == ["coffee shops in Berlin", "dentist in Sydney"]
    assert created["total_queries"] == 2
    assert created["title"] == "coffee shops in Berlin 等 2 个搜索词"
    assert created["params"]["proxy"] == "socks5://bob:***@127.0.0.1:1080"
    assert created["params"]["max_results"] == 300 and created["params"]["concurrency"] == 12
    assert created["params"]["hl"] == "en" and created["params"]["gl"] == ""
    tid = created["id"]
    assert secret1 not in client.get(f"/api/tasks/{tid}").text
    assert secret1 not in client.get("/api/tasks").text

    final = wait_task(client, tid, timeout=20.0)
    assert final["status"] == "failed", final
    assert final["error"] and "SOCKS" in final["error"]
    assert secret1 not in final["error"]
    assert final["results_count"] == 0 and final["email_count"] == 0 and final["places_found"] == 0
    assert final["finished_at"]
    logs = client.get(f"/api/tasks/{tid}/logs").json()["logs"]
    assert len(logs) >= 2
    assert any("失败" in entry["message"] for entry in logs)
    assert secret1 not in json.dumps(logs, ensure_ascii=False)
    # 无结果任务导出 -> 400；结果列表为空
    for fmt in ("csv", "xlsx", "json"):
        er = client.get(f"/api/tasks/{tid}/export?format={fmt}")
        assert er.status_code == 400, (fmt, er.status_code, er.text)
        assert isinstance(er.json().get("detail"), str) and er.json()["detail"]
    empty = client.get(f"/api/tasks/{tid}/results").json()
    assert empty["total"] == 0 and empty["items"] == []
    # 原始代理密码不得落盘
    assert scan_dir_for_bytes(server.data_dir, secret1) == []
    assert client.delete(f"/api/tasks/{tid}").json() == {"ok": True}
    assert client.get(f"/api/tasks/{tid}").status_code == 404

    # keywords × locations 组合
    secret2 = "TopSecretComboPw987"
    proxy2 = f"socks5://combo:{secret2}@127.0.0.1:1080"
    r = client.post("/api/tasks", json={
        "keywords": ["coffee shop", "dentist"],
        "locations": ["Berlin", "Sydney"],
        "proxy": proxy2,
    })
    assert r.status_code == 201, r.text
    assert secret2 not in r.text
    combo = r.json()
    assert combo["params"]["queries"] == [
        "coffee shop in Berlin", "coffee shop in Sydney",
        "dentist in Berlin", "dentist in Sydney",
    ]
    assert combo["total_queries"] == 4
    assert combo["title"] == "coffee shop in Berlin 等 4 个搜索词"
    assert combo["params"]["proxy"] == "socks5://combo:***@127.0.0.1:1080"
    f2 = wait_task(client, combo["id"], timeout=20.0)
    assert f2["status"] == "failed" and secret2 not in (f2["error"] or "")
    assert scan_dir_for_bytes(server.data_dir, secret2) == []
    assert client.delete(f"/api/tasks/{combo['id']}").json() == {"ok": True}

    # 无 locations：直接使用 keywords；单查询标题不带后缀
    r = client.post("/api/tasks", json={"keywords": ["dentist"], "proxy": proxy2})
    assert r.status_code == 201, r.text
    one = r.json()
    assert one["params"]["queries"] == ["dentist"] and one["total_queries"] == 1
    assert one["title"] == "dentist"
    assert wait_task(client, one["id"], timeout=20.0)["status"] == "failed"
    assert client.delete(f"/api/tasks/{one['id']}").json() == {"ok": True}

    # queries 优先；多行空白折叠；大小写去重
    r = client.post("/api/tasks", json={
        "keywords": ["ignored"],
        "locations": ["Nowhere"],
        "queries": ["  plumbers   in Austin ", "Plumbers in Austin", "  "],
        "proxy": proxy2,
    })
    assert r.status_code == 201, r.text
    q = r.json()
    assert q["params"]["queries"] == ["plumbers in Austin"]
    assert q["total_queries"] == 1 and q["title"] == "plumbers in Austin"
    assert q["params"]["keywords"] == ["ignored"]
    assert wait_task(client, q["id"], timeout=20.0)["status"] == "failed"
    assert client.delete(f"/api/tasks/{q['id']}").json() == {"ok": True}

    # 查询数量上限 100
    r = client.post("/api/tasks", json={
        "keywords": [f"kw{i}" for i in range(120)],
        "proxy": proxy2,
    })
    assert r.status_code == 201, r.text
    big = r.json()
    assert len(big["params"]["queries"]) == 100 and big["total_queries"] == 100
    assert big["title"] == "kw0 等 100 个搜索词"
    assert big["params"]["queries"][0] == "kw0" and big["params"]["queries"][-1] == "kw99"
    assert wait_task(client, big["id"], timeout=20.0)["status"] == "failed"
    assert client.delete(f"/api/tasks/{big['id']}").json() == {"ok": True}


# ---------------------------------------------------------------------------
# 06 settings / API key security / local mock LLM
# ---------------------------------------------------------------------------
class LocalLLMServer:
    """127.0.0.1 上的 OpenAI 兼容 Mock 服务（仅测试用，不访问外网）。"""

    def __init__(self) -> None:
        self.mode = "ok"
        self.records: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                try:
                    body = json.loads(raw.decode("utf-8")) if raw else None
                except Exception:
                    body = raw.decode("utf-8", "replace")
                auth = self.headers.get("Authorization") or ""
                outer.records.append({
                    "path": self.path,
                    "authorization": auth,
                    "content_type": self.headers.get("Content-Type"),
                    "body": body,
                })
                status = 200
                ctype = "application/json"
                if outer.mode == "ok":
                    data = json.dumps({"choices": [{"message": {"content": "pong"}}]}).encode("utf-8")
                elif outer.mode == "echo401":
                    status = 401
                    data = json.dumps({"error": {"message": f"invalid api key: {auth}"}}).encode("utf-8")
                elif outer.mode == "notjson":
                    ctype = "text/html"
                    data = b"<html>gateway error</html>"
                elif outer.mode == "nochoices":
                    data = json.dumps({"error": f"bad key {auth}"}).encode("utf-8")
                else:
                    status = 500
                    data = b"{}"
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, fmt, *args):
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}/v1"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> "LocalLLMServer":
        self._thread.start()
        return self

    def __exit__(self, *args) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=3)


def test_06_settings_security_and_local_llm_test(client, server):
    # 默认设置响应
    r = client.get("/api/settings")
    assert r.status_code == 200
    s = r.json()
    assert set(s) == SETTINGS_KEYS
    assert s == {
        "base_url": DEFAULT_BASE_URL,
        "model": DEFAULT_MODEL,
        "api_key_masked": "",
        "configured": True,
        "engine_label": f"AI 大模型 · {DEFAULT_MODEL}",
        "ui_language": "zh-CN",
    }
    assert "api_key" not in s

    # 非免密地址才走无 Key 本地规则；不对默认内网服务做连接测试。
    local = client.put("/api/settings", json={
        "base_url": "https://qa.invalid/v1", "model": "qa", "clear_key": True,
    }).raise_for_status().json()
    assert local["configured"] is False and "本地规则" in local["engine_label"]

    # 测试连接支持未保存的临时覆盖（仅本次测试，不落盘）：
    # body 中的非空 api_key 优先于已保存配置（当前已保存 Key 为空），因此会进入连接阶段
    unsaved = "sk-unsaved-body-key-0000"
    t = client.post(
        "/api/settings/test",
        json={"base_url": "http://127.0.0.1:1/v1", "model": "x", "api_key": unsaved},
    )
    assert t.status_code == 200
    tj = t.json()
    assert set(tj) == {"ok", "message", "latency_ms"}
    assert tj["ok"] is False and isinstance(tj["latency_ms"], int)
    assert "连接失败" in tj["message"], tj["message"]
    assert "尚未配置 API Key" not in tj["message"]
    assert unsaved not in t.text
    # 不落盘：设置仍为未配置，响应与磁盘均无明文 Key
    s_after = client.get("/api/settings").json()
    assert s_after["configured"] is False and s_after["api_key_masked"] == ""
    assert unsaved not in client.get("/api/settings").text
    assert scan_dir_for_bytes(server.data_dir, unsaved) == []

    # 无 body：仍按已保存配置判断（Key 为空 -> 明确提示未配置，不发起外网请求）
    t_none = client.post("/api/settings/test")
    assert t_none.status_code == 200
    tn = t_none.json()
    assert tn["ok"] is False and "API Key" in tn["message"]

    # 空串 / 纯空白字段回退到已保存配置（同样提示未配置）
    t_blank = client.post(
        "/api/settings/test",
        json={"base_url": "  ", "model": "", "api_key": "   "},
    )
    assert t_blank.status_code == 200
    tb = t_blank.json()
    assert tb["ok"] is False and "API Key" in tb["message"]

    secret = "sk-qa-fake-1234567890abcd"
    try:
        # 保存假 Key -> 只返回打码值
        r = client.put("/api/settings", json={"api_key": secret, "model": "deepseek-chat"})
        assert r.status_code == 200
        assert secret not in r.text
        s2 = r.json()
        assert set(s2) == SETTINGS_KEYS
        assert s2["configured"] is True and s2["api_key_masked"] == "sk-q…abcd"
        assert s2["engine_label"] == "AI 大模型 · deepseek-chat"
        assert secret not in client.get("/api/settings").text
        assert client.get("/api/settings").json()["api_key_masked"] == "sk-q…abcd"
        h = client.get("/api/health").json()
        assert h["llm_configured"] is True and h["llm_engine_label"] == "AI 大模型 · deepseek-chat"
        assert secret not in json.dumps(h, ensure_ascii=False)
        assert secret not in client.get("/api/tasks").text

        # 假 Key + 不存在的本地 base_url：连接立即失败、ok=false、不回显 Key
        rr = client.put("/api/settings", json={"base_url": "http://127.0.0.1:1/v1", "api_key": secret})
        assert rr.status_code == 200 and rr.json()["base_url"] == "http://127.0.0.1:1/v1"
        dead = client.post("/api/settings/test")
        assert dead.status_code == 200 and secret not in dead.text
        dj = dead.json()
        assert dj["ok"] is False and dj["message"] and isinstance(dj["latency_ms"], int)

        # 留空 / 纯空白 = 保留原值
        for payload in ({"api_key": ""}, {"api_key": "   "}, {"model": "deepseek-chat"}):
            rr = client.put("/api/settings", json=payload)
            assert rr.status_code == 200
            jj = rr.json()
            assert jj["configured"] is True and jj["api_key_masked"] == "sk-q…abcd"
            assert secret not in rr.text

        # 模型更新同步到 engine_label 与 health
        rr = client.put("/api/settings", json={"model": "deepseek-reasoner"})
        jj = rr.json()
        assert jj["model"] == "deepseek-reasoner"
        assert jj["engine_label"] == "AI 大模型 · deepseek-reasoner"
        hh = client.get("/api/health").json()
        assert hh["llm_model"] == "deepseek-reasoner" and "deepseek-reasoner" in hh["llm_engine_label"]

        # 本地 Mock LLM：测试连接（失败/成功路径均不得泄露 Key）
        with LocalLLMServer() as llm:
            rr = client.put("/api/settings", json={
                "base_url": llm.base_url, "model": "qa-model", "api_key": secret,
            })
            assert rr.status_code == 200
            assert rr.json()["configured"] is True and rr.json()["base_url"] == llm.base_url

            llm.mode = "echo401"
            resp = client.post("/api/settings/test")
            assert resp.status_code == 200
            assert secret not in resp.text, resp.text
            body = resp.json()
            assert body["ok"] is False and "401" in body["message"]
            assert isinstance(body["latency_ms"], int) and body["latency_ms"] >= 0
            rec = llm.records[-1]
            assert rec["path"] == "/v1/chat/completions"
            assert rec["authorization"] == f"Bearer {secret}"
            assert isinstance(rec["body"], dict) and rec["body"]["model"] == "qa-model"

            llm.mode = "ok"
            resp = client.post("/api/settings/test")
            body = resp.json()
            assert resp.status_code == 200 and secret not in resp.text
            assert body["ok"] is True and "qa-model" in body["message"]

            # 未保存覆盖：body 中的 api_key/model 仅用于本次测试；base_url 缺省回退已保存值
            override_key = "sk-unsaved-override-7777"
            resp_ovr = client.post(
                "/api/settings/test",
                json={"api_key": override_key, "model": "override-model"},
            )
            assert resp_ovr.status_code == 200 and override_key not in resp_ovr.text
            ovr = resp_ovr.json()
            assert ovr["ok"] is True and "override-model" in ovr["message"]
            rec = llm.records[-1]
            assert rec["authorization"] == f"Bearer {override_key}"
            assert isinstance(rec["body"], dict) and rec["body"]["model"] == "override-model"
            # 已保存配置未被修改，未保存 Key 未落盘
            s_ovr = client.get("/api/settings").json()
            assert s_ovr["configured"] is True and s_ovr["api_key_masked"] == "sk-q…abcd"
            assert s_ovr["model"] == "qa-model" and s_ovr["base_url"] == llm.base_url
            assert secret not in json.dumps(s_ovr, ensure_ascii=False)
            assert override_key not in client.get("/api/settings").text
            assert scan_dir_for_bytes(server.data_dir, override_key) == []

            # 空 / 纯空白字段回退已保存配置（使用已保存 Key、模型与 base_url）
            resp_fb = client.post(
                "/api/settings/test",
                json={"base_url": "", "model": "  ", "api_key": "   "},
            )
            assert resp_fb.status_code == 200 and secret not in resp_fb.text
            fb = resp_fb.json()
            assert fb["ok"] is True and "qa-model" in fb["message"]
            rec = llm.records[-1]
            assert rec["authorization"] == f"Bearer {secret}"
            assert isinstance(rec["body"], dict) and rec["body"]["model"] == "qa-model"

            llm.mode = "notjson"
            resp = client.post("/api/settings/test")
            body = resp.json()
            assert secret not in resp.text and body["ok"] is False and "JSON" in body["message"]

            llm.mode = "nochoices"
            resp = client.post("/api/settings/test")
            body = resp.json()
            assert secret not in resp.text and body["ok"] is False and "choices" in body["message"]

            # clear_key 清空（即使同时传了 api_key）
            rr = client.put("/api/settings", json={"clear_key": True, "api_key": "sk-should-not-stick-9999"})
            jj = rr.json()
            assert jj["configured"] is False and jj["api_key_masked"] == ""
            assert "本地规则" in jj["engine_label"]
            assert "sk-should-not-stick-9999" not in rr.text
            h2 = client.get("/api/health").json()
            assert h2["llm_configured"] is False and "本地规则" in h2["llm_engine_label"]
            # 清除后再测试连接 -> 明确提示未配置
            t2 = client.post("/api/settings/test").json()
            assert t2["ok"] is False and "API Key" in t2["message"]

            # 从有密钥的外部服务切回免密预设，不得沿用或落盘旧密钥。
            client.put("/api/settings", json={"api_key": secret}).raise_for_status()
            switched = client.put("/api/settings", json={
                "base_url": DEFAULT_BASE_URL, "model": DEFAULT_MODEL,
            }).raise_for_status().json()
            assert switched == s
            assert secret not in (server.data_dir / "settings.json").read_text(encoding="utf-8")
    finally:
        client.put(
            "/api/settings",
            json={"clear_key": True, "base_url": DEFAULT_BASE_URL, "model": DEFAULT_MODEL},
        )

    final = client.get("/api/settings").json()
    assert final == s


# ---------------------------------------------------------------------------
# 07 proxy masking (demo + live) & demo ignores inputs
# ---------------------------------------------------------------------------
def test_07_proxy_masking_demo_live_and_demo_inputs_ignored(client, server):
    # demo + 代理：参数打码；demo 忽略输入，固定 12 家 / 3 个演示查询
    secret = "TopSecretDemoProxy987"
    proxy = f"http://alice:{secret}@127.0.0.1:8080"
    r = client.post("/api/tasks", json={
        "demo": True,
        "keywords": ["ignored keyword"],
        "locations": ["Nowhere"],
        "queries": ["ignored query"],
        "max_results": 1,
        "proxy": proxy,
    })
    assert r.status_code == 201, r.text
    assert secret not in r.text
    created = r.json()
    assert created["mode"] == "demo"
    assert created["params"]["demo"] is True
    assert created["params"]["queries"] == DEMO_QUERIES
    assert created["params"]["max_results"] == 4
    assert created["params"]["proxy"] == "http://alice:***@127.0.0.1:8080"
    tid = created["id"]
    assert secret not in client.get(f"/api/tasks/{tid}").text
    assert secret not in client.get("/api/tasks").text
    # 取消以缩短等待时间（同时验证取消响应也不泄露）
    c = client.post(f"/api/tasks/{tid}/cancel")
    assert c.status_code == 200 and secret not in c.text
    final = wait_task(client, tid, terminal=("cancelled", "completed"), timeout=15.0)
    assert final["status"] == "cancelled", final
    logs = client.get(f"/api/tasks/{tid}/logs").json()["logs"]
    assert secret not in json.dumps(logs, ensure_ascii=False)
    assert secret not in client.get(f"/api/tasks/{tid}").text
    # 代理密码不得落盘（含 SQLite WAL）
    assert scan_dir_for_bytes(server.data_dir, secret) == []
    assert client.delete(f"/api/tasks/{tid}").json() == {"ok": True}

    # live + 代理：响应 / 任务 / 列表 / 日志 / 错误 / 磁盘均不得出现明文密码
    secret2 = "TopSecretLiveProxy654"
    proxy2 = f"socks5://dave:{secret2}@127.0.0.1:1080"
    r = client.post("/api/tasks", json={"queries": ["coffee shops in Berlin"], "proxy": proxy2})
    assert r.status_code == 201, r.text
    assert secret2 not in r.text
    created2 = r.json()
    assert created2["params"]["proxy"] == "socks5://dave:***@127.0.0.1:1080"
    tid2 = created2["id"]
    assert secret2 not in client.get(f"/api/tasks/{tid2}").text
    assert secret2 not in client.get("/api/tasks").text
    final2 = wait_task(client, tid2, timeout=20.0)
    assert final2["status"] == "failed"
    assert secret2 not in (final2["error"] or "")
    logs2 = client.get(f"/api/tasks/{tid2}/logs").json()["logs"]
    assert secret2 not in json.dumps(logs2, ensure_ascii=False)
    assert scan_dir_for_bytes(server.data_dir, secret2) == []
    assert client.delete(f"/api/tasks/{tid2}").json() == {"ok": True}


def test_07b_proxy_without_scheme_must_not_leak_password(client, server):
    secret = "TopSecretNoScheme321"
    proxy = f"carol:{secret}@127.0.0.1:8080"
    r = client.post("/api/tasks", json={"demo": True, "proxy": proxy})
    assert r.status_code == 201, r.text
    tid = r.json()["id"]
    try:
        masked_proxy = r.json().get("params", {}).get("proxy")
        assert masked_proxy == "carol:***@127.0.0.1:8080", masked_proxy
        get_text = client.get(f"/api/tasks/{tid}").text
        list_text = client.get("/api/tasks").text
        disk_hits = scan_dir_for_bytes(server.data_dir, secret)
        leaks = {
            "POST params.proxy": masked_proxy,
            "POST leaks": secret in r.text,
            "GET /api/tasks/{id} leaks": secret in get_text,
            "GET /api/tasks leaks": secret in list_text,
            "disk files": [Path(p).name for p in disk_hits],
        }
        assert not (leaks["POST leaks"] or leaks["GET /api/tasks/{id} leaks"]
                    or leaks["GET /api/tasks leaks"] or leaks["disk files"]), f"明文密码泄露: {leaks}"
    finally:
        client.post(f"/api/tasks/{tid}/cancel")
        wait_task(client, tid, terminal=("cancelled", "completed"), timeout=15.0)
        client.delete(f"/api/tasks/{tid}")


# ---------------------------------------------------------------------------
# 08 cancel / 409 delete / concurrent tasks isolation
# ---------------------------------------------------------------------------
def test_08_cancel_running_preserves_results_and_delete_rules(client, server):
    # 1) 运行中删除 -> 409；取消 -> cancelled 且保留已有结果；重复取消幂等；删除后 404
    created = _create_demo(client)
    tid_a = created["id"]
    wait_until(
        lambda: (lambda t: t["status"] == "running" and t["results_count"] >= 1)(_task(client, tid_a)),
        timeout=20.0, interval=0.08, message="demo task running with partial results",
    )
    mid = _task(client, tid_a)
    assert 1 <= mid["results_count"] < 12, mid
    d = client.delete(f"/api/tasks/{tid_a}")
    assert d.status_code == 409, d.text
    assert "取消" in d.json().get("detail", "")
    assert _task(client, tid_a)["status"] in ("running", "queued")

    c = client.post(f"/api/tasks/{tid_a}/cancel")
    assert c.status_code == 200
    cancelled = wait_task(client, tid_a, terminal=("cancelled", "completed"), timeout=15.0)
    assert cancelled["status"] == "cancelled", cancelled
    partial = cancelled["results_count"]
    assert 1 <= partial < 12, partial
    assert "已保留" in cancelled["message"] and str(partial) in cancelled["message"]
    assert cancelled["finished_at"] and cancelled["error"] is None
    # 保留的结果可读、可导出
    res = client.get(f"/api/tasks/{tid_a}/results?limit=50").json()
    assert res["total"] == partial and len(res["items"]) == partial
    assert all(it["task_id"] == tid_a for it in res["items"])
    exp = client.get(f"/api/tasks/{tid_a}/export?format=csv")
    assert exp.status_code == 200
    rows = list(csv.reader(io.StringIO(exp.content.decode("utf-8-sig"))))
    assert len(rows) == partial + 1 and rows[0] == EXPECTED_HEADERS
    # 重复取消（已取消）幂等
    c2 = client.post(f"/api/tasks/{tid_a}/cancel")
    assert c2.status_code == 200 and c2.json()["status"] == "cancelled"
    assert c2.json()["results_count"] == partial
    # 删除已取消任务 -> 成功，之后所有端点 404，DB 行清理
    assert client.delete(f"/api/tasks/{tid_a}").json() == {"ok": True}
    for path in (
        f"/api/tasks/{tid_a}",
        f"/api/tasks/{tid_a}/results",
        f"/api/tasks/{tid_a}/logs",
        f"/api/tasks/{tid_a}/export?format=csv",
    ):
        assert client.get(path).status_code == 404, path
    assert client.post(f"/api/tasks/{tid_a}/cancel").status_code == 404
    assert client.delete(f"/api/tasks/{tid_a}").status_code == 404
    assert _db_counts(server, tid_a) == (0, 0, 0)

    # 2) 并发提交两个 demo 任务：单 worker 顺序完成、不串数据；
    #    排队中的任务取消后 0 结果、导出 400
    tid_c = _create_demo(client)["id"]
    created_d = _create_demo(client)
    tid_d = created_d["id"]
    assert created_d["status"] == "queued", created_d["status"]
    wait_until(
        lambda: _task(client, tid_c)["status"] == "running",
        timeout=15.0, interval=0.08, message="task C running",
    )
    assert _task(client, tid_d)["status"] == "queued"
    # 排队中的任务也不允许删除（409），需先取消
    dq = client.delete(f"/api/tasks/{tid_d}")
    assert dq.status_code == 409, dq.text
    assert _task(client, tid_d)["status"] == "queued"

    created_e = _create_demo(client)
    tid_e = created_e["id"]
    assert created_e["status"] == "queued"
    ce = client.post(f"/api/tasks/{tid_e}/cancel")
    assert ce.status_code == 200
    te = wait_task(client, tid_e, terminal=("cancelled", "completed", "failed"), timeout=10.0)
    assert te["status"] == "cancelled" and te["results_count"] == 0
    assert "已取消" in te["message"] and te["finished_at"]
    for fmt in ("csv", "xlsx", "json"):
        er = client.get(f"/api/tasks/{tid_e}/export?format={fmt}")
        assert er.status_code == 400, (fmt, er.status_code, er.text)
    assert client.delete(f"/api/tasks/{tid_e}").json() == {"ok": True}

    done_c = wait_task(client, tid_c, timeout=35.0)
    snapshot_d = _task(client, tid_d)
    assert snapshot_d["started_at"] is None or snapshot_d["started_at"] >= done_c["finished_at"]
    done_d = wait_task(client, tid_d, timeout=35.0)
    assert done_c["status"] == "completed" and done_d["status"] == "completed"
    for t in (done_c, done_d):
        assert t["results_count"] == 12 and t["email_count"] == 12
        assert t["places_found"] == 12 and t["enriched_count"] == 12 and t["ai_done_count"] == 12
        assert t["done_queries"] == 3 and t["total_queries"] == 3
        assert t["progress"] == 100 and t["error"] is None and t["finished_at"]
        assert t["params"]["queries"] == DEMO_QUERIES
    assert done_c["id"] != done_d["id"]
    assert done_c["finished_at"] <= done_d["started_at"], (done_c["finished_at"], done_d["started_at"])
    assert done_c["started_at"] <= done_d["started_at"]

    # 两任务结果/日志互不串数据
    demo_names = {p["name"] for p in demo_data.all_demo_places()}
    demo_keys = {p["place_key"] for p in demo_data.all_demo_places()}
    for tid in (tid_c, tid_d):
        rr = client.get(f"/api/tasks/{tid}/results?limit=50").json()
        assert rr["total"] == 12 and len(rr["items"]) == 12
        assert all(it["task_id"] == tid for it in rr["items"])
        assert {it["name"] for it in rr["items"]} == demo_names
        assert {it["place_key"] for it in rr["items"]} == demo_keys
        logs = client.get(f"/api/tasks/{tid}/logs?limit=2000").json()["logs"]
        assert len(logs) >= 10
        assert "演示完成" in logs[-1]["message"]
        assert logs[-1]["message"].endswith("（数据均为虚构示例）")
    with sqlite3.connect(str(server.data_dir / "app.db"), timeout=10) as conn:
        for tid in (tid_c, tid_d):
            n_res = conn.execute("SELECT COUNT(*) FROM results WHERE task_id=?", (tid,)).fetchone()[0]
            n_logs = conn.execute("SELECT COUNT(*) FROM logs WHERE task_id=?", (tid,)).fetchone()[0]
            api_logs = len(client.get(f"/api/tasks/{tid}/logs?limit=2000").json()["logs"])
            assert n_res == 12, (tid, n_res)
            assert n_logs == api_logs, (tid, n_logs, api_logs)
            # 所有结果/日志都严格归属本任务
            assert conn.execute("SELECT COUNT(*) FROM results WHERE task_id=? AND task_id<>?", (tid, tid)).fetchone()[0] == 0
        keys_c = {r[0] for r in conn.execute("SELECT place_key FROM results WHERE task_id=?", (tid_c,))}
        keys_d = {r[0] for r in conn.execute("SELECT place_key FROM results WHERE task_id=?", (tid_d,))}
        assert keys_c == keys_d == demo_keys

    # 已完成任务取消幂等（仍为 completed，结果保留）
    rc = client.post(f"/api/tasks/{tid_c}/cancel")
    assert rc.status_code == 200 and rc.json()["status"] == "completed"
    assert rc.json()["results_count"] == 12
    # 清理
    for tid in (tid_c, tid_d):
        assert client.delete(f"/api/tasks/{tid}").json() == {"ok": True}
        assert client.get(f"/api/tasks/{tid}").status_code == 404


# ---------------------------------------------------------------------------
# 09 delete completed task
# ---------------------------------------------------------------------------
def test_09_delete_completed_task_removes_everything(client, server, ctx):
    task = _completed_demo_task(client, ctx)
    tid = task["id"]
    assert task["status"] == "completed" and task["results_count"] == 12
    assert client.get(f"/api/tasks/{tid}/export?format=json").status_code == 200
    assert client.delete(f"/api/tasks/{tid}").json() == {"ok": True}
    assert client.get(f"/api/tasks/{tid}").status_code == 404
    assert client.post(f"/api/tasks/{tid}/cancel").status_code == 404
    assert client.delete(f"/api/tasks/{tid}").status_code == 404
    assert client.get(f"/api/tasks/{tid}/results").status_code == 404
    assert client.get(f"/api/tasks/{tid}/logs").status_code == 404
    assert client.get(f"/api/tasks/{tid}/export?format=csv").status_code == 404
    assert tid not in [t["id"] for t in _all_tasks(client)]
    assert _db_counts(server, tid) == (0, 0, 0)
    ctx["demo_task_id"] = None


# ---------------------------------------------------------------------------
# 10 optional UI smoke with real local browser (no external resources)
# ---------------------------------------------------------------------------
def test_10_ui_smoke_real_browser(server, ctx):
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:  # pragma: no cover
        pytest.skip(f"playwright not available: {exc}")

    try:
        pw = sync_playwright().start()
    except Exception as exc:  # pragma: no cover
        pytest.skip(f"playwright start failed: {exc}")

    browser = None
    errors: list[str] = []
    try:
        for channel in ("msedge", "chrome", None):
            kwargs = {"headless": True}
            if channel:
                kwargs["channel"] = channel
            try:
                browser = pw.chromium.launch(**kwargs)
                break
            except Exception:
                browser = None
        if browser is None:
            pytest.skip("no local browser (msedge/chrome/chromium) available")

        with server.client() as client:
            demo = _completed_demo_task(client, ctx)
        history = [demo]
        page = browser.new_page(viewport={"width": 1366, "height": 900})
        page.route("**/*", lambda route: route.continue_()
                   if route.request.url.startswith(server.base_url + "/") else route.abort())
        page.route("**/api/tasks", lambda route: route.fulfill(json={"tasks": history}))
        page.on("console", lambda msg: errors.append(f"console.{msg.type}: {msg.text}") if msg.type == "error" else None)
        page.on("pageerror", lambda exc: errors.append(f"pageerror: {exc}"))
        page.goto(server.base_url + "/", wait_until="domcontentloaded", timeout=20000)
        page.wait_for_selector(".task-item", timeout=15000)
        assert page.locator(".task-item").count() >= 1
        assert page.locator("#googleStatusText").inner_text().strip() != ""
        assert page.locator("#llmStatusText").inner_text().strip() != ""

        page.locator("#welcomeCard").wait_for(state="visible", timeout=5000)
        assert page.locator("#detailPanel").is_hidden()
        completed_item = page.locator('.task-item[data-status="completed"]').first
        completed_item.wait_for(timeout=10000)
        completed_item.click()
        page.wait_for_function(
            "() => document.querySelectorAll('#resultsBody tr').length >= 12", timeout=15000
        )
        rows = page.locator("#resultsBody tr")
        assert rows.count() >= 12, rows.count()
        table_text = page.locator("#resultsBody").inner_text()
        assert "Nordhain Coffee Roasters" in table_text
        page.wait_for_function(
            "() => (document.querySelector('#detailStatusBadge')?.textContent || '').trim() === '已完成'",
            timeout=10000,
        )
        # 日志区域已渲染
        page.wait_for_function("() => document.querySelectorAll('#logList .log-row').length >= 1", timeout=10000)
        # A newer demo must not displace an older live task on page load.
        live = dict(demo, id="qa-live", mode="live", title="Synthetic live", params={},
                    results_count=0, places_found=0, email_count=0, ai_done_count=0, enriched_count=0)
        history.append(live)
        page.route("**/api/tasks/qa-live", lambda route: route.fulfill(json=live))
        page.route("**/api/tasks/qa-live/logs*", lambda route: route.fulfill(json={"logs": []}))
        page.route("**/api/tasks/qa-live/results*", lambda route: route.fulfill(
            json={"items": [], "total": 0, "limit": 50, "offset": 0}))
        page.reload(wait_until="domcontentloaded")
        page.locator("#detailTitle", has_text="Synthetic live").wait_for(timeout=5000)
        assert "Nordhain Coffee Roasters" not in page.locator("#resultsBody").inner_text()
        assert errors == [], f"browser console/page errors: {errors}"
    finally:
        if browser is not None:
            try:
                browser.close()
            except Exception:
                pass
        try:
            pw.stop()
        except Exception:
            pass
