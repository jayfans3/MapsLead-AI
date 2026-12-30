"""QA 独立验收：静态资源、前端与后端契约、源代码语法。"""
from __future__ import annotations

import ast
import csv
import io
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from bs4 import BeautifulSoup
from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = ROOT / "app" / "static"
INDEX = STATIC_DIR / "index.html"
APP_JS = STATIC_DIR / "app.js"
STYLES = STATIC_DIR / "styles.css"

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
SETTINGS_KEYS = {"base_url", "model", "api_key_masked", "configured", "engine_label"}


# ---------------------------------------------------------------------------
# syntax checks
# ---------------------------------------------------------------------------
def test_python_sources_parse():
    files = sorted((ROOT / "app").rglob("*.py")) + [ROOT / "run.py"] + sorted((ROOT / "scripts").rglob("*.py"))
    assert len(files) >= 8
    for path in files:
        source = path.read_text(encoding="utf-8")
        ast.parse(source, filename=str(path))  # 语法错误会直接抛出


def test_node_check_app_js():
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    proc = subprocess.run([node, "--check", str(APP_JS)], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr or proc.stdout


# ---------------------------------------------------------------------------
# static assets / offline constraints
# ---------------------------------------------------------------------------
def test_index_references_only_local_existing_assets():
    html = INDEX.read_text(encoding="utf-8")
    soup = BeautifulSoup(html, "html.parser")

    scripts = soup.find_all("script")
    assert scripts, "index.html 未引用任何脚本"
    for tag in scripts:
        src = (tag.get("src") or "").strip()
        if not src:
            continue  # inline script
        src = src.split("?", 1)[0]  # 允许 ?v= 缓存版本号
        assert not re.match(r"^(https?:)?//", src, re.I), f"发现外网脚本: {src}"
        # 允许相对路径（应用挂在子路径时按页面根解析）与绝对站内路径，但不能是站外地址
        if src.startswith("/static/"):
            target = STATIC_DIR / src[len("/static/"):]
        elif src.startswith("/"):
            target = STATIC_DIR / src.lstrip("/")
        else:
            assert src.startswith("static/"), f"脚本应为站内路径: {src}"
            target = STATIC_DIR / src[len("static/"):]
        assert target.is_file(), f"脚本引用的文件不存在: {src} -> {target}"
    script_srcs = [t.get("src") for t in scripts if t.get("src")]
    assert any(s.endswith("app.js") for s in script_srcs), "未引用 app.js"
    assert any("defer" in t.attrs for t in scripts if (t.get("src") or "").endswith("app.js"))

    links = soup.find_all("link")
    for tag in links:
        href = (tag.get("href") or "").strip()
        href = href.split("?", 1)[0]  # 允许 ?v= 缓存版本号
        rel = (tag.get("rel") or [""])[0] if tag.get("rel") else ""
        if not href or href.startswith("data:"):
            continue
        assert not re.match(r"^(https?:)?//", href, re.I), f"发现外网资源: {href}"
        if href.startswith("/static/"):
            target = STATIC_DIR / href[len("/static/"):]
        elif href.startswith("/"):
            target = STATIC_DIR / href.lstrip("/")
        elif href.startswith("static/"):
            target = STATIC_DIR / href[len("static/"):]
        else:
            target = STATIC_DIR / href
        assert target.is_file(), f"link[{rel}] 引用文件不存在: {href}"
    styles = [t.get("href") for t in links if (t.get("href") or "").endswith("styles.css")]
    assert styles, "缺少 styles.css 引用"

    # 不应有外网 iframe / img / @import
    assert not soup.find_all("iframe"), "index.html 不应包含 iframe"
    for img in soup.find_all("img"):
        assert not re.match(r"^(https?:)?//", img.get("src") or "", re.I), img


def test_styles_css_has_no_external_urls():
    css = STYLES.read_text(encoding="utf-8")
    assert "@import" not in css, "styles.css 不应使用 @import"
    assert not re.search(r"url\(\s*['\"]?\s*(?:https?:)?//", css, re.I), "styles.css 含外网 URL"


def test_app_js_uses_utf8_lf_and_cache_dom_ids_exist():
    js = APP_JS.read_text(encoding="utf-8")  # 可被 UTF-8 解码
    html = INDEX.read_text(encoding="utf-8")
    m = re.search(r"const ids = \[(.*?)\];", js, re.S)
    assert m, "未找到 cacheDom 的 ids 列表"
    ids = re.findall(r"'([A-Za-z0-9_]+)'", m.group(1))
    assert len(ids) >= 60, len(ids)
    missing = [i for i in ids if f'id="{i}"' not in html]
    assert not missing, f"app.js 引用了 index.html 中不存在的元素 id: {missing}"
    assert len(ids) == len(set(ids)), "cacheDom ids 存在重复"


# ---------------------------------------------------------------------------
# frontend <-> backend API contract
# ---------------------------------------------------------------------------
def _routes() -> dict[str, set[str]]:
    import app.main as main

    out: dict[str, set[str]] = {}

    def collect(routes):
        for route in routes:
            path = getattr(route, "path", None)
            methods = getattr(route, "methods", None)
            if path and methods:
                out.setdefault(path, set()).update(methods)
            # 新版 FastAPI 把 include_router 的路由收进嵌套路由对象，不再平铺。
            original = getattr(route, "original_router", None)
            if original is not None:
                collect(original.routes)

    collect(main.app.routes)
    return out


def test_app_js_api_paths_match_backend_routes():
    js = APP_JS.read_text(encoding="utf-8")
    routes = _routes()

    api_consts = dict(re.findall(r"(\w+):\s*'(/api/[^']*)'", js))
    assert api_consts.get("health") == "/api/health"
    assert api_consts.get("settings") == "/api/settings"
    assert api_consts.get("settingsTest") == "/api/settings/test"
    assert api_consts.get("tasks") == "/api/tasks"

    for key, path in api_consts.items():
        assert path in routes, f"前端常量 {key}={path} 在后端不存在"
    assert "GET" in routes["/api/health"]
    assert {"GET"} <= routes["/api/settings"] and "PUT" in routes["/api/settings"]
    assert "POST" in routes["/api/settings/test"]
    assert {"GET", "POST"} <= routes["/api/tasks"]

    # 任务子资源路径（前端拼接使用）
    expected_suffix = {
        "/cancel": "POST",
        "/results": "GET",
        "/logs": "GET",
        "/export": "GET",
    }
    for suffix, method in expected_suffix.items():
        matched = [p for p in routes if p.endswith("{task_id}" + suffix)]
        assert matched, f"后端缺少 {suffix} 路由"
        assert any(method in routes[p] for p in matched), f"{matched} 不支持 {method}"
        assert suffix in js, f"app.js 未调用 {suffix}"
    assert "GET" in routes.get("/api/tasks/{task_id}", set())
    assert "DELETE" in routes.get("/api/tasks/{task_id}", set())

    # 导出格式集合一致
    from app.main import EXPORT_FORMATS

    fmt_match = re.search(r"EXPORT_FORMATS\s*=\s*\{([^}]*)\}", js)
    assert fmt_match, "未找到前端 EXPORT_FORMATS"
    js_formats = set(re.findall(r"([a-z]+)\s*:", fmt_match.group(1)))
    assert set(EXPORT_FORMATS) == {"csv", "xlsx", "json"}
    assert js_formats == set(EXPORT_FORMATS), (js_formats, set(EXPORT_FORMATS))


def test_app_js_payload_fields_match_schema():
    from app.schemas import SettingsUpdate, TaskCreate

    js = APP_JS.read_text(encoding="utf-8")
    task_fields = set(TaskCreate.model_fields)
    for field in ("keywords", "locations", "queries", "max_results", "enrich", "proxy",
                  "headless", "demo", "concurrency", "hl", "gl"):
        assert field in task_fields, f"TaskCreate 缺少字段 {field}"
    for field in ("keywords", "locations", "max_results", "enrich", "proxy", "headless",
                  "concurrency", "demo"):
        assert re.search(r"\b" + field + r"\b", js), f"app.js 未使用任务字段 {field}"

    settings_fields = set(SettingsUpdate.model_fields)
    assert {"base_url", "model", "api_key", "clear_key"} <= settings_fields
    for field in ("base_url", "model", "api_key", "clear_key"):
        assert re.search(r"\b" + field + r"\b", js), f"app.js 未使用设置字段 {field}"
    # 前端不应读取明文 api_key 字段（只允许 api_key_masked）
    assert not re.search(r"\b(?:settings|s|state\.settings)\.api_key\b(?!_masked)", js), "前端读取了明文 api_key"


def _strip_js_strings(js: str) -> str:
    """去掉字符串字面量，避免把 i18n 键（'app.task.xxx'）误判成属性访问。"""
    return re.sub(
        r"'(?:\\.|[^'\\\n])*'|\"(?:\\.|[^\"\\\n])*\"|`(?:\\.|[^`\\])*`",
        "''",
        js,
    )


def test_app_js_consumed_fields_are_in_contract():
    js = APP_JS.read_text(encoding="utf-8")
    code = _strip_js_strings(js)

    task_props = set(re.findall(r"\btask\.([a-z_][a-z0-9_]*)", code))
    assert task_props, "未解析到 task.* 访问"
    assert task_props <= TASK_KEYS, f"前端访问了契约外的 task 字段: {sorted(task_props - TASK_KEYS)}"
    # 关键字段确实被使用
    for key in ("results_count", "email_count", "places_found", "enriched_count",
                "ai_done_count", "done_queries", "total_queries", "started_at", "finished_at",
                "progress", "message", "error", "mode", "status"):
        assert key in task_props, key

    result_row_props = set(re.findall(r"\br\.([a-z_][a-z0-9_]*)", code))
    assert result_row_props, "未解析到结果行 r.* 访问"
    assert result_row_props <= RESULT_KEYS, f"结果表访问了契约外字段: {sorted(result_row_props - RESULT_KEYS)}"

    rec_props = set(re.findall(r"\brec\.([a-z_][a-z0-9_]*)", code))
    allowed_rec = RESULT_KEYS | LOG_KEYS
    assert rec_props <= allowed_rec, f"详情/日志渲染访问了契约外字段: {sorted(rec_props - allowed_rec)}"

    hdata_props = set(re.findall(r"\b(?:hdata|state\.health)\??\.([a-z_][a-z0-9_]*)", code))
    assert hdata_props <= HEALTH_KEYS, f"health 字段不一致: {sorted(hdata_props - HEALTH_KEYS)}"
    for key in ("google_reachable", "google_proxy_reachable", "llm_configured", "llm_engine_label", "llm_model"):
        assert key in hdata_props, key

    # 设置相关字段（字符串方法等噪声排除后）
    for key in ("api_key_masked", "configured", "engine_label", "model"):
        assert key in js, key
        assert key in SETTINGS_KEYS, key


def test_app_js_regression_guards_results_sync_and_settings_test():
    js = APP_JS.read_text(encoding="utf-8")

    m = re.search(r"function resultsSyncSignature\(task\)\s*\{(.*?)\n  \}", js, re.S)
    assert m, "未找到 resultsSyncSignature(task)"
    sig_body = m.group(1)
    # 状态或计数任一变化都必须改变签名，从而触发结果重取
    for key in ("task.id", "task.status", "task.results_count", "task.email_count", "task.ai_done_count"):
        assert key in sig_body, f"resultsSyncSignature 未纳入 {key}"

    m2 = re.search(r"async function testSettings\(\)\s*\{(.*?)\n  \}", js, re.S)
    assert m2, "未找到 testSettings()"
    test_body = m2.group(1)
    assert "API.settingsTest" in test_body and "POST" in test_body
    # 测试连接应发送当前表单值（不落盘），而不是只调用无 body 的测试接口
    assert "payload = settingsPayload()" in test_body and "json: payload" in test_body
    payload = re.search(r"function settingsPayload\(\)\s*\{(.*?)\n  \}", js, re.S)
    assert payload and "!isKeylessService()" in payload.group(1)
    for field in ("baseUrlInput.value", "modelInput.value", "apiKeyInput.value"):
        assert field in payload.group(1), f"settingsPayload 未读取当前表单字段 {field}"


def test_export_headers_match_contract_and_examples():
    from app import exporter

    assert exporter.EXPORT_HEADERS == EXPECTED_HEADERS
    assert len(EXPECTED_HEADERS) == 28

    csv_path = ROOT / "examples" / "demo_results.csv"
    rows = list(csv.reader(io.StringIO(csv_path.read_bytes().decode("utf-8-sig"))))
    assert rows[0] == EXPECTED_HEADERS
    assert len(rows) == 13
    assert all(len(r) == 28 for r in rows)

    wb = load_workbook(ROOT / "examples" / "demo_results.xlsx", read_only=True)
    ws = wb.active
    assert [c.value for c in next(ws.iter_rows(min_row=1, max_row=1))] == EXPECTED_HEADERS
