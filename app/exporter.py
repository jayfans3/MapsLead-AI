"""Export results to CSV (utf-8-sig), XLSX (openpyxl) and JSON."""
from __future__ import annotations

import csv
import io
import json
import re
from datetime import datetime
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

# 固定顺序的中文表头 -> 结果字段名
COLUMNS: list[tuple[str, str]] = [
    ("公司名称", "name"),
    ("行业", "industry"),
    ("Google Maps 类目", "category"),
    ("公司介绍", "description"),
    ("公司定位", "positioning"),
    ("AI 可解决的问题", "ai_opportunities"),
    ("电话", "phone"),
    ("邮箱", "emails"),
    ("网址", "website"),
    ("Facebook", "facebook"),
    ("Instagram", "instagram"),
    ("LinkedIn", "linkedin"),
    ("X (Twitter)", "twitter"),
    ("TikTok", "tiktok"),
    ("YouTube", "youtube"),
    ("地址", "address"),
    ("评分", "rating"),
    ("评论数", "reviews"),
    ("价格区间", "price"),
    ("营业时间", "hours"),
    ("纬度", "latitude"),
    ("经度", "longitude"),
    ("Plus Code", "plus_code"),
    ("Google Maps 链接", "maps_url"),
    ("来源搜索词", "source_query"),
    ("数据来源", "is_demo"),
    ("分析方式", "analyzed_by"),
    ("抓取时间", "created_at"),
]
EXPORT_HEADERS: list[str] = [h for h, _ in COLUMNS]

# 列宽（字符数）
COLUMN_WIDTHS: dict[str, int] = {
    "公司名称": 26,
    "行业": 16,
    "Google Maps 类目": 20,
    "公司介绍": 48,
    "公司定位": 42,
    "AI 可解决的问题": 56,
    "电话": 18,
    "邮箱": 30,
    "网址": 32,
    "Facebook": 30,
    "Instagram": 30,
    "LinkedIn": 30,
    "X (Twitter)": 28,
    "TikTok": 28,
    "YouTube": 30,
    "地址": 40,
    "评分": 8,
    "评论数": 10,
    "价格区间": 10,
    "营业时间": 42,
    "纬度": 12,
    "经度": 12,
    "Plus Code": 16,
    "Google Maps 链接": 40,
    "来源搜索词": 30,
    "数据来源": 22,
    "分析方式": 24,
    "抓取时间": 20,
}

WRAP_HEADERS = {
    "公司介绍",
    "公司定位",
    "AI 可解决的问题",
    "地址",
    "营业时间",
    "Google Maps 链接",
    "网址",
    "来源搜索词",
}

DEMO_SOURCE_LABEL = "演示数据（虚构示例）"
LIVE_SOURCE_LABEL = "Google Maps"

PHONE_RE = re.compile(r"^\+\d[\d\s\-().]{5,}$")
DANGEROUS_PREFIXES = ("=", "+", "-", "@")
NUMERIC_XLSX_HEADERS = {"评分", "评论数", "纬度", "经度"}


# ---------------------------------------------------------------- normalize

def _as_list(value: Any) -> list[str]:
    if isinstance(value, (list, tuple)):
        return [str(x).strip() for x in value if str(x).strip()]
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return []
        try:
            parsed = json.loads(s)
            if isinstance(parsed, list):
                return [str(x).strip() for x in parsed if str(x).strip()]
        except Exception:
            pass
        return [x.strip() for x in s.split(";") if x.strip()]
    return []


def _as_dict(value: Any) -> dict:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        s = value.strip()
        if s:
            try:
                parsed = json.loads(s)
                if isinstance(parsed, dict):
                    return parsed
            except Exception:
                pass
    return {}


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


def _is_demo(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    s = str(value or "").strip().lower()
    return s in ("1", "true", "yes", "y")


def _format_time(value: Any) -> str:
    if value is None:
        return ""
    s = str(value).strip()
    if not s:
        return ""
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone()
        return dt.strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return s


def _format_hours(hours: Any) -> str:
    d = _as_dict(hours)
    parts = [f"{k}: {v}" for k, v in d.items() if str(k).strip() and str(v or "").strip()]
    return "; ".join(parts)


def _format_opportunities(opps: Any) -> str:
    items = _as_list(opps)
    return "\n".join(f"{i}. {item}" for i, item in enumerate(items, 1))


def _text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _row_values(result: dict) -> dict[str, Any]:
    """Field values keyed by header in export order (raw typed values)."""
    r = result or {}
    emails = _as_list(r.get("emails"))
    is_demo = _is_demo(r.get("is_demo"))
    return {
        "公司名称": _text(r.get("name")),
        "行业": _text(r.get("industry")),
        "Google Maps 类目": _text(r.get("category")),
        "公司介绍": _text(r.get("description")),
        "公司定位": _text(r.get("positioning")),
        "AI 可解决的问题": _format_opportunities(r.get("ai_opportunities")),
        "电话": _text(r.get("phone")),
        "邮箱": "; ".join(emails),
        "网址": _text(r.get("website")),
        "Facebook": _text(r.get("facebook")),
        "Instagram": _text(r.get("instagram")),
        "LinkedIn": _text(r.get("linkedin")),
        "X (Twitter)": _text(r.get("twitter")),
        "TikTok": _text(r.get("tiktok")),
        "YouTube": _text(r.get("youtube")),
        "地址": _text(r.get("address")),
        "评分": _to_float(r.get("rating")),
        "评论数": _to_int(r.get("reviews")),
        "价格区间": _text(r.get("price")),
        "营业时间": _format_hours(r.get("hours")),
        "纬度": _to_float(r.get("latitude")),
        "经度": _to_float(r.get("longitude")),
        "Plus Code": _text(r.get("plus_code")),
        "Google Maps 链接": _text(r.get("maps_url")),
        "来源搜索词": _text(r.get("source_query")),
        "数据来源": DEMO_SOURCE_LABEL if is_demo else LIVE_SOURCE_LABEL,
        "分析方式": _text(r.get("analyzed_by")),
        "抓取时间": _format_time(r.get("created_at")),
    }


# ---------------------------------------------------------------- formula safety

def _is_phone_number(value: str) -> bool:
    return bool(PHONE_RE.match(value.strip()))


def _csv_safe(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    if not value:
        return value
    stripped = value.lstrip()
    if stripped[:1] in DANGEROUS_PREFIXES and not _is_phone_number(value):
        return "'" + value
    return value


def _xlsx_needs_text_guard(value: str) -> bool:
    if not isinstance(value, str) or not value:
        return False
    stripped = value.lstrip()
    return stripped[:1] in DANGEROUS_PREFIXES and not _is_phone_number(value)


# ---------------------------------------------------------------- CSV

def _csv_cell(header: str, value: Any) -> str:
    if value is None:
        return ""
    if header == "评分" and isinstance(value, float):
        text = f"{value:.1f}"
    elif header in ("纬度", "经度") and isinstance(value, float):
        text = f"{value:.6f}"
    elif isinstance(value, (int, float)):
        text = str(value)
    else:
        text = str(value)
    if header in NUMERIC_XLSX_HEADERS:
        # 数值型单元格不当作公式文本处理
        return text
    return _csv_safe(text)


def export_csv(results: list[dict]) -> bytes:
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(EXPORT_HEADERS)
    for result in results or []:
        row = _row_values(result)
        writer.writerow([_csv_cell(h, row.get(h)) for h in EXPORT_HEADERS])
    return ("\ufeff" + buf.getvalue()).encode("utf-8")


# ---------------------------------------------------------------- XLSX

def export_xlsx(results: list[dict]) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "线索结果"

    header_fill = PatternFill("solid", fgColor="1F4E79")
    header_font = Font(bold=True, color="FFFFFF", size=11)
    thin = Side(style="thin", color="D9D9D9")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    for col_idx, header in enumerate(EXPORT_HEADERS, 1):
        cell = ws.cell(row=1, column=col_idx, value=header)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = border
        ws.column_dimensions[get_column_letter(col_idx)].width = COLUMN_WIDTHS.get(header, 18)
    ws.row_dimensions[1].height = 24
    ws.freeze_panes = "A2"

    for row_idx, result in enumerate(results or [], 2):
        row = _row_values(result)
        max_lines = 1
        for col_idx, header in enumerate(EXPORT_HEADERS, 1):
            raw = row.get(header)
            cell = ws.cell(row=row_idx, column=col_idx)
            if header in ("评分", "评论数", "纬度", "经度"):
                if raw is None or raw == "":
                    cell.value = None
                else:
                    cell.value = raw
                    if header == "评分":
                        cell.number_format = "0.0"
                    elif header == "评论数":
                        cell.number_format = "0"
                    else:
                        cell.number_format = "0.000000"
                cell.alignment = Alignment(horizontal="right", vertical="top")
            else:
                text = "" if raw is None else str(raw)
                cell.value = text
                if isinstance(raw, str) and _xlsx_needs_text_guard(text):
                    # 强制按文本写入，避免 "=" 开头被 Excel 当作公式
                    cell.data_type = "s"
                    cell.number_format = "@"
                cell.alignment = Alignment(
                    vertical="top", wrap_text=(header in WRAP_HEADERS)
                )
                if text and header in WRAP_HEADERS:
                    width = max(8, COLUMN_WIDTHS.get(header, 18))
                    est = 0
                    for line in text.splitlines() or [""]:
                        est += max(1, -(-len(line) // width))
                    max_lines = max(max_lines, est)
            cell.border = border
        if max_lines > 1:
            ws.row_dimensions[row_idx].height = min(180, max(18, max_lines * 14.5))

    last_col = get_column_letter(len(EXPORT_HEADERS))
    last_row = max(1, len(results or []) + 1)
    ws.auto_filter.ref = f"A1:{last_col}{last_row}"

    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


# ---------------------------------------------------------------- JSON

JSON_FIELDS = [
    "place_key", "name", "category", "industry", "description", "positioning",
    "ai_opportunities", "phone", "website", "emails", "facebook", "instagram",
    "linkedin", "twitter", "youtube", "tiktok", "address", "rating", "reviews",
    "price", "hours", "latitude", "longitude", "plus_code", "maps_url",
    "source_query", "is_demo", "analyzed_by", "extra", "created_at",
]


def _json_item(result: dict) -> dict:
    r = result or {}
    return {
        "place_key": _text(r.get("place_key")),
        "name": _text(r.get("name")),
        "category": _text(r.get("category")),
        "industry": _text(r.get("industry")),
        "description": _text(r.get("description")),
        "positioning": _text(r.get("positioning")),
        "ai_opportunities": _as_list(r.get("ai_opportunities")),
        "phone": _text(r.get("phone")),
        "website": _text(r.get("website")),
        "emails": _as_list(r.get("emails")),
        "facebook": _text(r.get("facebook")),
        "instagram": _text(r.get("instagram")),
        "linkedin": _text(r.get("linkedin")),
        "twitter": _text(r.get("twitter")),
        "youtube": _text(r.get("youtube")),
        "tiktok": _text(r.get("tiktok")),
        "address": _text(r.get("address")),
        "rating": _to_float(r.get("rating")),
        "reviews": _to_int(r.get("reviews")),
        "price": _text(r.get("price")),
        "hours": _as_dict(r.get("hours")),
        "latitude": _to_float(r.get("latitude")),
        "longitude": _to_float(r.get("longitude")),
        "plus_code": _text(r.get("plus_code")),
        "maps_url": _text(r.get("maps_url")),
        "source_query": _text(r.get("source_query")),
        "is_demo": 1 if _is_demo(r.get("is_demo")) else 0,
        "analyzed_by": _text(r.get("analyzed_by")),
        "extra": _as_dict(r.get("extra")),
        "created_at": _text(r.get("created_at")),
    }


def export_json(results: list[dict]) -> bytes:
    items = [_json_item(r) for r in (results or [])]
    return json.dumps(items, ensure_ascii=False, indent=2).encode("utf-8")
