"""QA 静态契约：自动发弹窗发件账号刷新与行业关键词 UI。"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "app" / "static"


def test_auto_send_dialog_account_and_keyword_controls_exist():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    for element_id in ("asAccount", "asAccountEmpty", "asGoAccounts", "asGoAccounts",
                       "asKwBox", "asFindKeywords", "asKwStatus", "asKwList", "asKwLinks"):
        assert f'id="{element_id}"' in html, f"index.html 缺少 #{element_id}"

    js = (STATIC / "auto_send.js").read_text(encoding="utf-8")
    # 打开弹窗时实时读取账号，解决“设置里新增账号后弹窗列不出来”的陈旧列表问题
    assert "/api/mail/accounts" in js and "async function refreshAccounts" in js
    open_form = js[js.index("async function openForm"):js.index("form.onsubmit")]
    assert "await refreshAccounts()" in open_form and "renderAccounts(" in open_form
    assert "renderAccounts(r ? (r.account_id || '') : '')" in open_form
    # 后台轮询重建下拉时保留当前选择
    assert "const keep = selected !== undefined ? selected : select.value" in js
    # 输入行业自动查询 Google 相关关键词与专业工具链接
    assert "/api/auto-send/keywords" in js
    assert "asFindKeywords" in js and "asKwList" in js and "asKwLinks" in js
    assert "asGoAccounts" in js

    css = (STATIC / "styles.css").read_text(encoding="utf-8")
    for cls in (".as-kw", ".as-kw-chip", ".as-kw-links", ".as-account-empty"):
        assert cls in css


def test_node_check_auto_send_js():
    node = shutil.which("node")
    if not node:
        return
    subprocess.run([node, "--check", str(STATIC / "auto_send.js")], check=True, timeout=30)
