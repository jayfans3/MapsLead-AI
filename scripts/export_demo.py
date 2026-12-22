"""Generate examples/demo_results.{csv,xlsx,json} and validate their contents.

Usage: python scripts/export_demo.py [--out examples]
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import demo_data, exporter  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="导出 12 家虚构演示企业为 CSV/XLSX/JSON")
    parser.add_argument("--out", default=str(ROOT / "examples"), help="输出目录（默认 examples）")
    args = parser.parse_args()

    out_dir = Path(args.out)
    info = demo_data.export_demo_examples(out_dir)
    paths = info["paths"]
    expected = info["count"]
    errors: list[str] = []

    # ---- CSV
    raw_csv = Path(paths["csv"]).read_bytes()
    if not raw_csv.startswith(b"\xef\xbb\xbf"):
        errors.append("CSV 缺少 utf-8-sig BOM")
    rows = list(csv.reader(io.StringIO(raw_csv.decode("utf-8-sig"))))
    csv_header, csv_rows = rows[0], rows[1:]
    if csv_header != exporter.EXPORT_HEADERS:
        errors.append(f"CSV 表头不匹配：{csv_header}")
    if len(csv_rows) != expected:
        errors.append(f"CSV 行数 {len(csv_rows)} != {expected}")
    if any(len(r) != len(csv_header) for r in csv_rows):
        errors.append("CSV 存在列数不一致的行")

    # ---- XLSX
    from openpyxl import load_workbook

    wb = load_workbook(paths["xlsx"])
    ws = wb.active
    xlsx_header = [ws.cell(row=1, column=c).value for c in range(1, len(exporter.EXPORT_HEADERS) + 1)]
    if xlsx_header != exporter.EXPORT_HEADERS:
        errors.append(f"XLSX 表头不匹配：{xlsx_header}")
    if ws.max_row != expected + 1:
        errors.append(f"XLSX 行数 {ws.max_row - 1} != {expected}")
    if ws.freeze_panes != "A2":
        errors.append("XLSX 未冻结首行")
    if not ws.auto_filter.ref:
        errors.append("XLSX 缺少筛选")
    formula_cells = [
        c.coordinate
        for row in ws.iter_rows()
        for c in row
        if c.data_type == "f"
    ]
    if formula_cells:
        errors.append(f"XLSX 存在公式单元格：{formula_cells[:5]}")

    # ---- JSON
    data = json.loads(Path(paths["json"]).read_text(encoding="utf-8"))
    if not isinstance(data, list) or len(data) != expected:
        errors.append(f"JSON 条数 {len(data) if isinstance(data, list) else type(data)} != {expected}")
    elif any(not isinstance(item.get("ai_opportunities"), list) or not isinstance(item.get("hours"), dict)
             or not isinstance(item.get("emails"), list) for item in data):
        errors.append("JSON 中 ai_opportunities/emails 应为数组、hours 应为对象")

    print(f"已生成 {expected} 家演示企业：")
    for kind, path in paths.items():
        size = Path(path).stat().st_size
        print(f"  - {kind.upper():4s} {path}  ({size} bytes)")
    if errors:
        print("校验失败：")
        for err in errors:
            print(f"  ! {err}")
        return 1
    print("校验通过：CSV 表头/12 行/BOM OK，XLSX 表头/12 行/冻结/筛选/无公式 OK，JSON 12 条/数组对象类型 OK。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
