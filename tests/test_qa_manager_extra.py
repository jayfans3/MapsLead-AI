"""QA 独立补测：TaskManager demo 流程进度单调性（BUG-02 回归）、API 层 build_queries 边界、mask_secret、httpx 代理归一化。"""
from __future__ import annotations

import asyncio

import pytest


@pytest.fixture()
def isolated(tmp_path, monkeypatch):
    import app.config as config
    import app.db as db

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "app.db")
    monkeypatch.setattr(config, "SETTINGS_PATH", tmp_path / "settings.json")
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "app.db")
    db.init_db()
    yield tmp_path


def _run_demo_recording_progress(isolated, monkeypatch) -> tuple[list[float], dict]:
    from app import db
    from app.demo_data import demo_queries
    from app.manager import TaskManager

    progress_record: list[float] = []
    real_update = db.update_task

    def recording_update(task_id, **fields):
        if "progress" in fields and fields["progress"] is not None:
            progress_record.append(float(fields["progress"]))
        return real_update(task_id, **fields)

    monkeypatch.setattr(db, "update_task", recording_update)
    manager = TaskManager()
    manager.demo_speed = 0.0  # 不等待，仅验证状态机与进度公式
    task = db.create_task("demo progress", "demo", {"queries": demo_queries()}, 3)

    async def run():
        db.update_task(task["id"], status="running", progress=1)
        await manager._run_demo(task["id"], asyncio.Event())

    asyncio.run(run())
    return progress_record, db.get_task(task["id"]) or {}


def test_demo_runner_final_state_contract(isolated, monkeypatch):
    progress_record, final = _run_demo_recording_progress(isolated, monkeypatch)
    assert progress_record, "demo 流程没有写入任何进度"
    assert progress_record[-1] == 100.0
    assert final["status"] == "completed"
    assert final["progress"] == 100
    assert final["results_count"] == 12
    assert final["email_count"] == 12
    assert final["places_found"] == 12
    assert final["enriched_count"] == 12
    assert final["ai_done_count"] == 12
    assert final["done_queries"] == 3 and final["total_queries"] == 3
    assert final["finished_at"] and final["error"] is None


def test_demo_progress_is_monotonic(isolated, monkeypatch):
    progress_record, _ = _run_demo_recording_progress(isolated, monkeypatch)
    backwards = [
        (round(a, 1), round(b, 1))
        for a, b in zip(progress_record, progress_record[1:])
        if b < a
    ]
    assert not backwards, f"进度出现回退 {backwards[:8]}；完整序列={progress_record}"
    # BUG-02 回归：搜索 5→30、富化 30→55、AI 55→100，最终 100
    assert progress_record[0] <= 5.0 and progress_record[-1] == 100.0
    assert all(0.0 <= p <= 100.0 for p in progress_record)


def test_normalize_httpx_proxy_edge_cases():
    from app.manager import normalize_httpx_proxy

    # 无 scheme、密码含 # ? /、IPv6 均需被正确解析并百分号编码后交给 httpx
    assert normalize_httpx_proxy("carol:TopSecretNoScheme321@127.0.0.1:8080") == (
        "http://carol:TopSecretNoScheme321@127.0.0.1:8080"
    )
    assert normalize_httpx_proxy("http://carol:pa#ss@127.0.0.1:8080") == (
        "http://carol:pa%23ss@127.0.0.1:8080"
    )
    assert normalize_httpx_proxy("http://carol:pa?ss@127.0.0.1:8080") == (
        "http://carol:pa%3Fss@127.0.0.1:8080"
    )
    assert normalize_httpx_proxy("http://carol:pa/ss@127.0.0.1:8080") == (
        "http://carol:pa%2Fss@127.0.0.1:8080"
    )
    assert normalize_httpx_proxy("u:p@[::1]:8080") == "http://u:p@[::1]:8080"
    assert normalize_httpx_proxy("socks5h://127.0.0.1:1080") == "socks5://127.0.0.1:1080"
    assert normalize_httpx_proxy("") is None and normalize_httpx_proxy(None) is None
    with pytest.raises(ValueError):
        normalize_httpx_proxy("ftp://127.0.0.1:21")


def test_api_build_queries_boundaries():
    from app.main import build_queries

    # queries 优先于 keywords/locations
    assert build_queries(["kw"], ["loc"], ["a in b", "  c  "]) == ["a in b", "c"]
    # keywords x locations
    assert build_queries(["coffee", "dentist"], ["Berlin", "Sydney"], []) == [
        "coffee in Berlin",
        "coffee in Sydney",
        "dentist in Berlin",
        "dentist in Sydney",
    ]
    # 无 locations 直接用 keywords
    assert build_queries(["coffee", "dentist"], [], []) == ["coffee", "dentist"]
    # 折叠空白、忽略大小写去重、跳过空项
    assert build_queries(["  Coffee   Shops ", "coffee shops", "", "   ", "Dentist"], [], []) == [
        "Coffee Shops",
        "Dentist",
    ]
    assert build_queries([], [], ["", "  ", "\t"]) == []
    assert build_queries([None, 123], [], []) == ["123"]  # type: ignore[list-item]
    # 最多 100 个
    many = build_queries([f"kw{i}" for i in range(150)], [], [])
    assert len(many) == 100 and many[0] == "kw0" and many[-1] == "kw99"
    combos = build_queries([f"kw{i}" for i in range(20)], [f"loc{i}" for i in range(10)], [])
    assert len(combos) == 100 and combos[0] == "kw0 in loc0" and combos[10] == "kw1 in loc0"


def test_mask_secret_edge_cases():
    from app.config import mask_secret

    assert mask_secret("") == ""
    assert mask_secret("short") == "••••••••"  # 长度 <= 8 完全遮盖
    assert mask_secret("12345678") == "••••••••"
    masked = mask_secret("sk-qa-1234567890abcd")
    assert masked == "sk-q…abcd"
    assert "1234567890" not in masked
