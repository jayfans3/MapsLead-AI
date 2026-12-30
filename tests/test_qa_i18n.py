"""QA 独立验收：多语种（i18n）前端语言包与后端语言设置。"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = ROOT / "app" / "static"
LOCALES_DIR = STATIC_DIR / "locales"
INDEX = STATIC_DIR / "index.html"
I18N_JS = STATIC_DIR / "i18n.js"
JS_FILES = ["app.js", "mail.js", "auto_send.js", "hooks.js"]
# 这些语言必须存在且互相覆盖（键集合一致）
REQUIRED_LANGS = ("zh-CN", "en-US")


@pytest.fixture()
def isolated(tmp_path, monkeypatch):
    """把配置与数据库指向临时目录，避免污染 data/。"""
    import app.config as config
    import app.db as db

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "app.db")
    monkeypatch.setattr(config, "SETTINGS_PATH", tmp_path / "settings.json")
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "app.db")
    db.init_db()
    yield tmp_path


def _node() -> str | None:
    return shutil.which("node")


def _load_dicts() -> dict[str, dict[str, str]]:
    """用 node 依次加载 i18n.js 与所有语言包，返回 {lang: {key: 文案}}。"""
    node = _node()
    if not node:
        pytest.skip("node not installed")
    files = [I18N_JS] + sorted(LOCALES_DIR.glob("*.js"))
    script = (
        "const fs=require('fs');const vm=require('vm');"
        "const files=JSON.parse(process.argv[1]);"
        "const ctx={window:{},console:console};"
        "ctx.window.window=ctx.window;ctx.globalThis=ctx.window;"
        "vm.createContext(ctx);"
        "for(const f of files){vm.runInContext(fs.readFileSync(f,'utf8'),ctx,{filename:f});}"
        "const d=ctx.window.I18N._dicts;const out={};"
        "for(const lang of Object.keys(d)){out[lang]=Object.keys(d[lang]).sort();}"
        "process.stdout.write(JSON.stringify(out));"
    )
    proc = subprocess.run(
        [node, "-e", script, json.dumps([str(f) for f in files])],
        capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    return json.loads(proc.stdout)


def _dict_values(lang: str) -> dict[str, str]:
    """读取单个语言包的键值（用于检查文案非空）。"""
    node = _node()
    if not node:
        pytest.skip("node not installed")
    files = [I18N_JS] + sorted(LOCALES_DIR.glob("*.js"))
    script = (
        "const fs=require('fs');const vm=require('vm');"
        "const files=JSON.parse(process.argv[1]);"
        "const ctx={window:{},console:console};"
        "ctx.window.window=ctx.window;ctx.globalThis=ctx.window;"
        "vm.createContext(ctx);"
        "for(const f of files){vm.runInContext(fs.readFileSync(f,'utf8'),ctx,{filename:f});}"
        "process.stdout.write(JSON.stringify(ctx.window.I18N._dicts[process.argv[2]]||{}));"
    )
    proc = subprocess.run(
        [node, "-e", script, json.dumps([str(f) for f in files]), lang],
        capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    return json.loads(proc.stdout)


def _html_keys() -> set[str]:
    soup = BeautifulSoup(INDEX.read_text(encoding="utf-8"), "html.parser")
    keys: set[str] = set()
    for el in soup.select("[data-i18n]"):
        keys.add(el["data-i18n"].strip())
    for el in soup.select("[data-i18n-attr]"):
        for pair in el["data-i18n-attr"].split(";"):
            parts = pair.split(":")
            if len(parts) == 2 and parts[1].strip():
                keys.add(parts[1].strip())
    return keys


def _js_keys() -> set[str]:
    keys: set[str] = set()
    pattern = re.compile(r"\b(?:tr|t)\(\s*'([a-z][a-z0-9_.]*)'\s*[,)]")
    for name in JS_FILES:
        path = STATIC_DIR / name
        if not path.exists():
            continue
        for match in pattern.finditer(path.read_text(encoding="utf-8")):
            keys.add(match.group(1))
    return keys


# ---------------------------------------------------------------------------
# 语言包文件
# ---------------------------------------------------------------------------
def test_i18n_runtime_and_locales_exist():
    assert I18N_JS.is_file(), "缺少 app/static/i18n.js"
    assert LOCALES_DIR.is_dir(), "缺少 app/static/locales 目录"
    files = {p.name for p in LOCALES_DIR.glob("*.js")}
    assert files, "locales 目录为空"
    for lang in REQUIRED_LANGS:
        assert any(f.startswith(lang + ".") for f in files), f"缺少 {lang} 语言包"


def test_required_locales_share_the_same_keys():
    dicts = _load_dicts()
    for lang in REQUIRED_LANGS:
        assert lang in dicts, f"语言包 {lang} 未注册"
    zh = set(dicts[REQUIRED_LANGS[0]])
    en = set(dicts[REQUIRED_LANGS[1]])
    missing_en = sorted(zh - en)
    missing_zh = sorted(en - zh)
    assert not missing_en, f"en-US 缺少文案: {missing_en[:10]}"
    assert not missing_zh, f"zh-CN 缺少文案: {missing_zh[:10]}"


def test_locale_entries_are_not_empty():
    for lang in REQUIRED_LANGS:
        values = _dict_values(lang)
        assert values, f"{lang} 语言包为空"
        empty = [k for k, v in values.items() if not str(v).strip()]
        assert not empty, f"{lang} 存在空文案: {empty[:10]}"


def test_every_marked_key_has_a_translation():
    dicts = _load_dicts()
    keys = _html_keys() | _js_keys()
    assert keys, "没有找到任何 i18n 键"
    for lang in REQUIRED_LANGS:
        available = set(dicts[lang])
        missing = sorted(keys - available)
        assert not missing, f"{lang} 缺少这些键: {missing[:15]}"


def test_index_html_loads_i18n_before_app_js():
    soup = BeautifulSoup(INDEX.read_text(encoding="utf-8"), "html.parser")
    srcs = [t.get("src") or "" for t in soup.find_all("script") if t.get("src")]
    assert any("i18n.js" in s for s in srcs), "index.html 未加载 i18n.js"
    assert any("locales/" in s for s in srcs), "index.html 未加载语言包"
    i18n_at = next(i for i, s in enumerate(srcs) if s.split("?")[0].endswith("/i18n.js"))
    locale_at = [i for i, s in enumerate(srcs) if "locales/" in s]
    app_at = next(i for i, s in enumerate(srcs) if s.split("?")[0].endswith("/app.js"))
    assert i18n_at < app_at, "i18n.js 必须在 app.js 之前加载"
    assert all(i > i18n_at for i in locale_at), "语言包必须在 i18n.js 之后加载"
    assert max(locale_at) < app_at, "语言包必须在 app.js 之前加载"


def test_language_switcher_controls_exist():
    html = INDEX.read_text(encoding="utf-8")
    for element_id in ("langSelect", "settingsLangSelect", "taskLangSelect"):
        assert f'id="{element_id}"' in html, f"缺少语言控件 {element_id}"


# ---------------------------------------------------------------------------
# 后端语言设置
# ---------------------------------------------------------------------------
def test_settings_payload_exposes_ui_language(isolated, monkeypatch):
    from fastapi.testclient import TestClient

    import app.main as main

    with TestClient(main.app) as client:
        r = client.get("/api/settings")
        assert r.status_code == 200
        assert r.json()["ui_language"] in ("zh-CN", "en-US")

        r = client.put("/api/settings", json={"ui_language": "en-US"})
        assert r.status_code == 200
        assert r.json()["ui_language"] == "en-US"
        assert client.get("/api/settings").json()["ui_language"] == "en-US"

        # 只改 LLM 配置不应重置界面语言
        r = client.put("/api/settings", json={"base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat"})
        assert r.status_code == 200
        assert r.json()["ui_language"] == "en-US"


def test_task_create_accepts_language_override():
    from app.schemas import TaskCreate

    assert TaskCreate(keywords=["a"], lang="en-US").lang == "en-US"
    assert TaskCreate(keywords=["a"], lang="").lang == ""
    assert TaskCreate(keywords=["a"], lang="klingon").lang == ""
