"""QA 独立验收：导出安全（公式注入/电话/结构）、AI 启发式规则、邮箱提取大输入性能。"""
from __future__ import annotations

import csv
import io
import json
import re
import statistics
import time
import zipfile
from pathlib import Path

import pytest
from openpyxl import load_workbook

from app import exporter

ROOT = Path(__file__).resolve().parent.parent

EXPECTED_HEADERS = [
    "公司名称", "行业", "Google Maps 类目", "公司介绍", "公司定位", "AI 可解决的问题",
    "电话", "邮箱", "网址", "Facebook", "Instagram", "LinkedIn", "X (Twitter)",
    "TikTok", "YouTube", "地址", "评分", "评论数", "价格区间", "营业时间", "纬度",
    "经度", "Plus Code", "Google Maps 链接", "来源搜索词", "数据来源", "分析方式", "抓取时间",
]

# 固定的危险样本（AGENTS.md：以 = + - @ 开头的单元格需转义或强制文本；纯电话号码可保留）
CALC_PAYLOAD = "=cmd|' /C calc'!A0"


def _dangerous_record() -> dict:
    return {
        "place_key": "qa-inj-1",
        "name": CALC_PAYLOAD,
        "category": "@SUM(1,2)",
        "industry": "+1+1",
        "description": "-2+3",
        "positioning": '=HYPERLINK("http://evil.invalid","x")',
        "ai_opportunities": [CALC_PAYLOAD, "@SUM(1,2)"],
        "phone": "+49 30 5550 1284",
        "website": "-https://evil.invalid/",
        "emails": ["=cmd@evil.invalid", "@x.invalid"],
        "facebook": "+cmd",
        "instagram": "=IG",
        "linkedin": "@LI",
        "twitter": "-TW",
        "youtube": "=YT",
        "tiktok": "@TT",
        "address": "=1+1, Berlin",
        "rating": 4.5,
        "reviews": 42,
        "price": "-2+3",
        "hours": {"Monday": "=9:00 AM-5:00 PM"},
        "latitude": -97.74306,
        "longitude": 30.26715,
        "plus_code": "@PC",
        "maps_url": "+https://www.google.com/maps/place/X",
        "source_query": "-query",
        "is_demo": 0,
        "analyzed_by": "=rule",
        "extra": {},
        "created_at": "2026-01-02T03:04:05+00:00",
    }


def _second_record() -> dict:
    return {
        "place_key": "qa-inj-2",
        "name": "  =leading-space",
        "category": "Plumber",
        "industry": "",
        "description": "normal text",
        "positioning": "normal",
        "ai_opportunities": ["=1+1"],
        "phone": "+1 (512) 555-0142",
        "website": "https://ok.invalid",
        "emails": [],
        "address": "1 Main St, Austin, TX",
        "rating": None,
        "reviews": None,
        "price": "$$",
        "hours": {},
        "latitude": 30.26715,
        "longitude": -97.74306,
        "plus_code": "",
        "maps_url": "",
        "source_query": "plumbers in Austin",
        "is_demo": 1,
        "analyzed_by": "本地规则",
        "extra": {},
        "created_at": "",
    }


def _is_dangerous(cell: str) -> bool:
    return bool(cell) and cell.lstrip()[:1] in ("=", "+", "-", "@")


# ---------------------------------------------------------------------------
# CSV
# ---------------------------------------------------------------------------
def test_csv_injection_guard_and_phone_preserved():
    records = [_dangerous_record(), _second_record()]
    raw = exporter.export_csv(records)
    assert raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8-sig")  # 必须能被 utf-8-sig 解析
    rows = list(csv.reader(io.StringIO(text)))
    assert rows[0] == EXPECTED_HEADERS
    assert len(rows) == 3

    header_idx = {h: i for i, h in enumerate(rows[0])}
    row1 = rows[1]
    # 表格结构：每行列数一致
    assert all(len(r) == 28 for r in rows)

    # 危险文本单元格必须加前缀转义，不以危险字符开头
    dangerous_headers = [
        "公司名称", "行业", "Google Maps 类目", "公司介绍", "公司定位", "邮箱", "网址",
        "Facebook", "Instagram", "LinkedIn", "X (Twitter)", "TikTok", "YouTube",
        "地址", "价格区间", "Plus Code", "Google Maps 链接", "来源搜索词", "分析方式",
    ]
    for header in dangerous_headers:
        val = row1[header_idx[header]]
        assert not _is_dangerous(val), f"{header} 仍以危险字符开头: {val!r}"
        assert val.startswith("'"), f"{header} 未加转义前缀: {val!r}"

    # 逐项核对具体样本
    assert row1[header_idx["公司名称"]] == "'" + CALC_PAYLOAD
    assert row1[header_idx["行业"]] == "'+1+1"
    assert row1[header_idx["Google Maps 类目"]] == "'@SUM(1,2)"
    assert row1[header_idx["公司介绍"]] == "'-2+3"
    assert row1[header_idx["邮箱"]].startswith("'=cmd@evil.invalid")
    assert row1[header_idx["地址"]] == "'=1+1, Berlin"
    # 营业时间以星期开头（非危险首字符），不需要引号前缀
    assert row1[header_idx["营业时间"]] == "Monday: =9:00 AM-5:00 PM"
    # 以序号开头的 AI 机会本身安全，不应被误加前缀
    assert row1[header_idx["AI 可解决的问题"]].startswith("1. =cmd|' /C calc'!A0")
    assert "\n2. @SUM(1,2)" in row1[header_idx["AI 可解决的问题"]]

    # 电话号码保持原样（不被加 ' 前缀，也不被 Excel 当公式）
    assert row1[header_idx["电话"]] == "+49 30 5550 1284"
    assert rows[2][header_idx["电话"]] == "+1 (512) 555-0142"

    # 第二行：前导空白 + "=" 仍会被转义（导出前会先 strip 文本）
    row2 = rows[2]
    assert row2[header_idx["公司名称"]] == "'=leading-space"
    assert not _is_dangerous(row2[header_idx["公司名称"]])

    # 数值列 / 数据来源列
    assert row1[header_idx["评分"]] == "4.5"
    assert row1[header_idx["评论数"]] == "42"
    assert row1[header_idx["纬度"]] == "-97.743060"
    assert row1[header_idx["经度"]] == "30.267150"
    assert row1[header_idx["数据来源"]] == "Google Maps"
    assert row2[header_idx["数据来源"]] == "演示数据（虚构示例）"
    assert row1[header_idx["抓取时间"]] == "2026-01-02 03:04:05" or re.match(
        r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$", row1[header_idx["抓取时间"]]
    )


# ---------------------------------------------------------------------------
# XLSX
# ---------------------------------------------------------------------------
def test_xlsx_injection_guard_types_and_reload():
    records = [_dangerous_record(), _second_record()]
    raw = exporter.export_xlsx(records)

    wb = load_workbook(io.BytesIO(raw))
    ws = wb.active
    assert ws.max_row == 3
    assert ws.max_column == 28
    headers = [ws.cell(row=1, column=c).value for c in range(1, 29)]
    assert headers == EXPECTED_HEADERS
    assert ws.freeze_panes == "A2"
    assert ws.auto_filter.ref == "A1:AB3"

    header_idx = {h: i + 1 for i, h in enumerate(headers)}
    # 无任何公式单元格（openpyxl 层 + 原始 XML 层双重验证）
    for row in ws.iter_rows():
        for cell in row:
            assert cell.data_type != "f", f"formula cell at {cell.coordinate}: {cell.value!r}"

    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        sheet_names = [n for n in zf.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")]
        assert sheet_names, "xlsx 缺少 worksheet XML"
        for name in sheet_names:
            xml = zf.read(name)
            assert not re.search(rb"<f[\s>/]", xml), f"{name} 含有公式元素 <f>"
            assert b"<f>" not in xml

    # 强制文本单元格：data_type == "s"，值保留原始文本
    guarded = [
        ("公司名称", CALC_PAYLOAD),
        ("行业", "+1+1"),
        ("Google Maps 类目", "@SUM(1,2)"),
        ("公司介绍", "-2+3"),
        ("公司定位", '=HYPERLINK("http://evil.invalid","x")'),
        ("邮箱", "=cmd@evil.invalid; @x.invalid"),
        ("网址", "-https://evil.invalid/"),
        ("Facebook", "+cmd"),
        ("Instagram", "=IG"),
        ("LinkedIn", "@LI"),
        ("X (Twitter)", "-TW"),
        ("TikTok", "@TT"),
        ("YouTube", "=YT"),
        ("地址", "=1+1, Berlin"),
        ("价格区间", "-2+3"),
        ("Plus Code", "@PC"),
        ("Google Maps 链接", "+https://www.google.com/maps/place/X"),
        ("来源搜索词", "-query"),
        ("分析方式", "=rule"),
    ]
    for header, expected in guarded:
        cell = ws.cell(row=2, column=header_idx[header])
        assert cell.data_type == "s", f"{header}: data_type={cell.data_type}"
        assert cell.value == expected, f"{header}: {cell.value!r}"
        assert cell.number_format == "@", f"{header}: number_format={cell.number_format!r}"

    hours_cell = ws.cell(row=2, column=header_idx["营业时间"])
    assert hours_cell.value == "Monday: =9:00 AM-5:00 PM"
    assert hours_cell.data_type == "s"

    # 电话保持原样为字符串
    phone_cell = ws.cell(row=2, column=header_idx["电话"])
    assert phone_cell.value == "+49 30 5550 1284"
    assert phone_cell.data_type == "s"
    assert ws.cell(row=3, column=header_idx["电话"]).value == "+1 (512) 555-0142"

    # 数值列保持数值类型
    assert ws.cell(row=2, column=header_idx["评分"]).value == 4.5
    assert isinstance(ws.cell(row=2, column=header_idx["评分"]).value, float)
    assert ws.cell(row=2, column=header_idx["评论数"]).value == 42
    assert isinstance(ws.cell(row=2, column=header_idx["评论数"]).value, int)
    assert ws.cell(row=2, column=header_idx["纬度"]).value == pytest.approx(-97.74306)
    assert ws.cell(row=2, column=header_idx["经度"]).value == pytest.approx(30.26715)
    assert ws.cell(row=2, column=header_idx["数据来源"]).value == "Google Maps"
    assert ws.cell(row=3, column=header_idx["数据来源"]).value == "演示数据（虚构示例）"

    # 第二行前导空白 + "=" 强制文本（openpyxl 载入时会去掉首尾空白，但 data_type 仍为字符串且不会成为公式）
    c2 = ws.cell(row=3, column=header_idx["公司名称"])
    assert c2.data_type == "s" and c2.number_format == "@"
    assert c2.value.strip() == "=leading-space"


def test_json_export_is_data_only():
    records = [_dangerous_record(), _second_record()]
    data = json.loads(exporter.export_json(records).decode("utf-8"))
    assert len(data) == 2
    assert data[0]["name"] == CALC_PAYLOAD  # JSON 保持数据原样（非表格公式语义）
    assert isinstance(data[0]["emails"], list) and isinstance(data[0]["ai_opportunities"], list)
    assert isinstance(data[0]["hours"], dict) and isinstance(data[0]["extra"], dict)
    assert data[0]["is_demo"] == 0 and data[1]["is_demo"] == 1


# ---------------------------------------------------------------------------
# AI heuristic
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "category,expected_industry",
    [
        ("Coffee shop", "咖啡/餐饮"),
        ("Dental clinic", "牙科/正畸"),
        ("Plumber", "管道/水电/本地服务"),
        ("Pet grooming", "本地服务 · Pet grooming"),
        ("", "本地服务"),
    ],
)
def test_heuristic_known_and_unknown_without_website(category, expected_industry):
    from app.ai import analyze_company_heuristic

    place = {
        "name": "No Site Co",
        "category": category,
        "address": "1 Test Street, Berlin, Germany",
        "source_query": "local services in Berlin, Germany",
        "rating": 4.6,
        "reviews": 25,
        "website": "",
        "emails": [],
        "facebook": "",
        "instagram": "",
        "extra": {},
    }
    res = analyze_company_heuristic(place)
    assert res["industry"] == expected_industry
    assert res["analyzed_by"] == "本地规则"
    for field in ("industry", "description", "positioning"):
        assert isinstance(res[field], str) and res[field].strip(), field
    opps = res["ai_opportunities"]
    assert isinstance(opps, list) and 3 <= len(opps) <= 4
    assert all(isinstance(x, str) and x.strip() for x in opps)
    assert len(set(opps)) == len(opps)
    joined = "\n".join(opps)
    # 无官网门店应被推荐建站/线上化相关机会
    assert any(k in joined for k in ("官网", "建站", "落地页", "线上")), opps
    assert "未发现官网" in joined or "搭建" in joined
    assert "Berlin" in res["description"] and "Berlin" in res["positioning"]


def test_heuristic_empty_place_does_not_crash_and_preserves_description():
    from app.ai import analyze_company_heuristic

    res = analyze_company_heuristic({})
    assert res["industry"] == "本地服务"
    assert res["description"] and res["positioning"]
    assert 3 <= len(res["ai_opportunities"]) <= 4

    existing = {
        "name": "Cafe X",
        "category": "Coffee shop",
        "description": "Original website intro.",
        "website": "https://cafe-x.invalid",
        "emails": ["info@cafe-x.invalid"],
        "facebook": "https://www.facebook.com/cafex",
    }
    res2 = analyze_company_heuristic(existing)
    assert res2["description"] == "Original website intro."
    assert res2["industry"] == "咖啡/餐饮"
    assert 3 <= len(res2["ai_opportunities"]) <= 4


# ---------------------------------------------------------------------------
# Email extraction performance on large inputs (must not hang / catastrophically backtrack)
# ---------------------------------------------------------------------------
def test_email_extraction_large_input_is_bounded():
    from app.scraper import utils

    cases = [
        ("spaces_200k", " " * 200_000 + "info@cafe-berlin.de", "info@cafe-berlin.de"),
        ("mid_spaces", "a" + " " * 200_000 + "info@cafe-berlin.de", "info@cafe-berlin.de"),
        ("newlines_200k", "\n" * 200_000 + "info@cafe-berlin.de", "info@cafe-berlin.de"),
        ("tabs_at", "info" + "\t" * 200_000 + "at" + "\t" * 200_000 + "x dot de", None),
        ("long_local", "a" * 200_000 + "@cafe-berlin.de", None),
        ("long_mailto", "<a href='mailto:" + "a" * 200_000 + "@x.com'>x</a>", None),
        ("spaces_at_words", ("x " + " " * 100_000) + "foo at bar dot de", "foo@bar.de"),
    ]
    timings = {}
    for name, html, expected in cases:
        started = time.perf_counter()
        emails = utils.extract_emails_from_html(html)
        elapsed = time.perf_counter() - started
        timings[name] = elapsed
        assert elapsed < 5.0, f"{name} took {elapsed:.2f}s (possible regex backtracking)"
        if expected is not None:
            assert expected in emails, f"{name}: {emails}"
        assert isinstance(emails, list) and len(emails) <= 5
    # 中位数应远低于阈值，确保不是刚好擦线
    assert statistics.median(timings.values()) < 1.0, timings
