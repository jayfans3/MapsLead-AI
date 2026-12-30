"""Application paths and lightweight settings (LLM config lives in data/settings.json)."""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from urllib.parse import urlsplit

BASE_DIR = Path(__file__).resolve().parent.parent
APP_DIR = Path(__file__).resolve().parent
STATIC_DIR = APP_DIR / "static"
DATA_DIR = Path(os.getenv("MAPS_DATA_DIR", str(BASE_DIR / "data")))
EXAMPLES_DIR = BASE_DIR / "examples"
DB_PATH = DATA_DIR / "app.db"
SETTINGS_PATH = DATA_DIR / "settings.json"
# 发件邮箱账号（与 LLM 配置分开存放，含密码，仅本机可见）
MAIL_ACCOUNTS_PATH = DATA_DIR / "mail_accounts.json"
# OAuth2 发件令牌（refresh_token / access_token，0600，仅本机可见）
MAIL_TOKENS_PATH = DATA_DIR / "mail_tokens.json"

APP_NAME = "MapsLead AI"
VERSION = "1.0.0"

INTERNAL_BASE_URL = "http://10.210.33.99:8000/v1"
INTERNAL_MODEL = "deepseek-v4.1-flash"
# 界面语言（全局默认）与任务级内容语言。zh-CN 为默认，en-US 为英文界面。
UI_LANGUAGES = ("zh-CN", "en-US")
DEFAULT_UI_LANGUAGE = "zh-CN"
DEFAULT_SETTINGS: dict[str, str] = {
    "base_url": INTERNAL_BASE_URL,
    "model": INTERNAL_MODEL,
    "api_key": "",
    "ui_language": DEFAULT_UI_LANGUAGE,
}
LEGACY_BASE_URL = "https://api.deepseek.com/v1"
OPENAI_BASE_URL = "https://api.openai.com/v1"
OPENAI_MODEL = "gpt-6.3-astra"


def internal_endpoint(base_url: str) -> bool:
    """Reserve the internal server for keyless requests, even with a different path."""
    try:
        url = urlsplit(base_url)
        return url.hostname == "10.210.33.99" and url.port == 8000
    except ValueError:
        return False


def llm_configured(settings: dict) -> bool:
    base = str(settings.get("base_url") or "").strip().rstrip("/")
    if internal_endpoint(base):
        return base == INTERNAL_BASE_URL and str(settings.get("model") or "").strip() == INTERNAL_MODEL
    return bool(base and str(settings.get("api_key") or "").strip())


def _read_saved_settings() -> dict[str, str] | None:
    # Only an absent directory entry qualifies for first-run defaults.
    try:
        SETTINGS_PATH.lstat()
    except FileNotFoundError:
        return None
    saved = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
    if not isinstance(saved, dict):
        raise ValueError("Invalid settings object")
    fields = {k: saved[k] for k in DEFAULT_SETTINGS if k in saved}
    if not all(isinstance(v, str) for v in fields.values()) or not any(v.strip() for v in fields.values()):
        raise ValueError("Invalid or empty settings")
    return fields


def load_settings() -> dict[str, str]:
    """Env vars seed the defaults; an explicitly saved settings.json overrides them."""
    try:
        saved = _read_saved_settings()
    except (OSError, ValueError, RecursionError):
        logging.getLogger(__name__).warning("无法读取 LLM 配置或配置无效，已禁用远程分析并切换至本地规则。")
        return {"base_url": OPENAI_BASE_URL, "model": OPENAI_MODEL, "api_key": "", "ui_language": DEFAULT_UI_LANGUAGE}
    s = dict.fromkeys(DEFAULT_SETTINGS, "")
    for env_key, key in (("LLM_BASE_URL", "base_url"), ("LLM_MODEL", "model"), ("LLM_API_KEY", "api_key")):
        val = os.getenv(env_key)
        if val:
            s[key] = val.strip()
    if saved is not None:
        # Never combine credentials and a different provider from another source.
        saved_base = saved.get("base_url", "").strip()
        if "base_url" in saved or saved.get("api_key", "").strip():
            if (saved_base or LEGACY_BASE_URL).rstrip("/") != (s["base_url"] or LEGACY_BASE_URL).rstrip("/"):
                s["api_key"] = ""
                s["model"] = ""
            s["base_url"] = saved_base
        s.update({k: v.strip() for k, v in saved.items()})
    elif not any(s.values()):
        return DEFAULT_SETTINGS.copy()
    if not s["base_url"]:
        s["base_url"] = LEGACY_BASE_URL if s["api_key"] else OPENAI_BASE_URL
    if internal_endpoint(s["base_url"]):
        s["api_key"] = ""
    if not s["model"]:
        s["model"] = "deepseek-chat" if s["base_url"].rstrip("/") == LEGACY_BASE_URL else OPENAI_MODEL
    if s.get("ui_language") not in UI_LANGUAGES:
        s["ui_language"] = DEFAULT_UI_LANGUAGE
    return s


def save_settings(settings: dict[str, str]) -> dict[str, str]:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    clean = {k: str(settings.get(k, "") or "").strip() for k in DEFAULT_SETTINGS}
    if internal_endpoint(clean["base_url"]):
        clean["api_key"] = ""
    if clean.get("ui_language") not in UI_LANGUAGES:
        # 只改 LLM 配置时不应把界面语言重置：沿用已保存的值。
        try:
            previous = _read_saved_settings() or {}
        except (OSError, ValueError, RecursionError):
            previous = {}
        clean["ui_language"] = (
            previous.get("ui_language")
            if previous.get("ui_language") in UI_LANGUAGES
            else DEFAULT_UI_LANGUAGE
        )
    SETTINGS_PATH.write_text(json.dumps(clean, ensure_ascii=False, indent=2), encoding="utf-8")
    return load_settings()


def mask_secret(secret: str) -> str:
    secret = secret or ""
    if not secret:
        return ""
    if len(secret) <= 8:
        return "••••••••"
    return f"{secret[:4]}…{secret[-4:]}"


def mask_proxy(url: str | None) -> str:
    """Mask proxy credentials without relying on urlsplit().password.

    支持无 scheme 的 ``user:pass@host:port``、未编码的 ``# ? /`` 密码以及 IPv6 主机。
    仅处理最后一个 ``@`` 之前的 userinfo：若含 ``:`` 则把第一个 ``:`` 之后的密码整体替换为 ``***``。
    """
    if not url:
        return ""
    s = str(url)
    at = s.rfind("@")
    if at == -1:
        return s
    head, tail = s[:at], s[at:]
    scheme = ""
    creds = head
    sep = head.find("://")
    if sep != -1:
        scheme = head[: sep + 3]
        creds = head[sep + 3 :]
    colon = creds.find(":")
    if colon == -1:
        # 只有用户名、没有密码：无所谓泄露，原样返回
        return s
    user = creds[:colon]
    return f"{scheme}{user}:***{tail}"
