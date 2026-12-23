"""发件邮箱账号配置与 SMTP 发送。

账号保存在本机 ``data/mail_accounts.json``（与 LLM 的 settings.json 分开），
密码只落在该文件里，接口响应只返回打码结果。发送只用于已批准的正式稿，
演示数据一律禁止外发。
"""
from __future__ import annotations

import html as html_lib
import json
import re
import secrets
import smtplib
import socket
import ssl
from email.message import EmailMessage
from email.utils import formataddr
from typing import Any

from . import config

# 协议：smtps = 隐式 SSL/TLS(465)；smtp = STARTTLS(587)；smtp_plain = 明文/本地中继(25)
PROTOCOLS: dict[str, str] = {
    "smtps": "SMTPS · SSL/TLS",
    "smtp": "SMTP · STARTTLS",
    "smtp_plain": "SMTP · 明文",
}
DEFAULT_PORTS: dict[str, int] = {"smtps": 465, "smtp": 587, "smtp_plain": 25}
TIMEOUT = 20
MAX_ACCOUNTS = 20


class MailSendError(Exception):
    """对外可读的发送失败原因（不含账号密码）。"""


def _mask(secret: str) -> str:
    secret = secret or ""
    if not secret:
        return ""
    if len(secret) <= 8:
        return "••••••••"
    return f"{secret[:2]}…{secret[-2:]}"


def valid_email(value: str) -> bool:
    """单个常用格式的邮箱；不接受显示名、逗号分隔或多个地址。"""
    value = str(value or "").strip()
    if len(value) > 254:
        return False
    local, _, domain = value.partition("@")
    if not local or len(local) > 64:
        return False
    if not re.fullmatch(r"[\w+-]+(?:\.[\w+-]+)*", local, re.ASCII):
        return False
    if "." not in domain:
        return False
    return all(
        re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", part)
        for part in domain.split(".")
    )


# ------------------------------------------------------------------ 存储

def accounts_path():
    return config.MAIL_ACCOUNTS_PATH


def load_accounts() -> list[dict]:
    """读取已保存账号（含密码）。文件缺失或损坏时返回空列表。"""
    try:
        raw = json.loads(accounts_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    items = raw.get("accounts") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        return []
    out = []
    for item in items:
        if isinstance(item, dict) and item.get("id"):
            out.append(dict(item))
    return out


def find(account_id: str) -> dict | None:
    for account in load_accounts():
        if account.get("id") == account_id:
            return account
    return None


def public_accounts() -> list[dict]:
    """对外列表：不含密码，仅给出掩码与是否已设置。"""
    items = []
    for account in load_accounts():
        items.append({
            "id": account.get("id", ""),
            "name": account.get("name", ""),
            "email": account.get("email", ""),
            "protocol": account.get("protocol", "smtp"),
            "protocol_label": PROTOCOLS.get(account.get("protocol", "smtp"), account.get("protocol", "")),
            "host": account.get("host", ""),
            "port": int(account.get("port") or 0),
            "username": account.get("username", ""),
            "password_masked": _mask(str(account.get("password") or "")),
            "has_password": bool(account.get("password")),
            "is_default": bool(account.get("is_default")),
        })
    return items


def normalize(data: dict, existing: dict | None = None) -> dict:
    """校验并补全账号字段。密码留空时沿用已保存的密码。"""
    data = dict(data or {})
    protocol = str(data.get("protocol") or "smtp").strip().lower()
    if protocol not in PROTOCOLS:
        raise ValueError("不支持的协议，请选择 SMTPS、SMTP(STARTTLS) 或明文 SMTP。")
    email = str(data.get("email") or "").strip()
    if not valid_email(email):
        raise ValueError("请填写有效的发件邮箱地址。")
    host = str(data.get("host") or "").strip()
    if not host or re.search(r"\s", host) or "/" in host:
        raise ValueError("请填写有效的 SMTP 服务器地址（不含协议前缀和路径）。")
    port = data.get("port")
    port = int(port) if port not in (None, "") else DEFAULT_PORTS[protocol]
    if not 1 <= port <= 65535:
        raise ValueError("端口需在 1–65535 之间。")
    password = data.get("password")
    if password is None or not str(password).strip():
        password = str((existing or {}).get("password") or "")
    else:
        password = str(password)
    # 用户名留空：有密码时默认用发件邮箱；无密码时保持为空（跳过登录）。
    username = str(data.get("username") or "").strip() or (email if password else "")
    account_id = str(data.get("id") or "").strip() or str((existing or {}).get("id") or "") or secrets.token_hex(8)
    name = str(data.get("name") or "").strip() or email
    return {
        "id": account_id,
        "name": name,
        "email": email,
        "protocol": protocol,
        "host": host,
        "port": port,
        "username": username,
        "password": password,
        "is_default": bool(data.get("is_default")),
    }


def resolve(data: dict) -> dict:
    """把请求里的账号字段解析成可用账号（沿用已保存的密码）。"""
    account_id = str((data or {}).get("id") or "").strip()
    return normalize(data, find(account_id) if account_id else None)


def save_accounts(items: list[dict]) -> list[dict]:
    """整体保存账号列表。空密码表示沿用原密码。"""
    if len(items) > MAX_ACCOUNTS:
        raise ValueError(f"最多保存 {MAX_ACCOUNTS} 个邮箱账号。")
    existing = {a.get("id"): a for a in load_accounts()}
    out: list[dict] = []
    seen: set[str] = set()
    for item in items:
        account_id = str((item or {}).get("id") or "").strip()
        account = normalize(item, existing.get(account_id) if account_id else None)
        if account["id"] in seen:
            raise ValueError("邮箱账号重复，请重新整理列表。")
        seen.add(account["id"])
        out.append(account)
    # 单一默认账号：勾了多个时只保留最先标记的那个；一个都没勾时取第一个。
    marked = False
    for account in out:
        if account["is_default"]:
            if marked:
                account["is_default"] = False
            marked = True
    if out and not any(a["is_default"] for a in out):
        out[0]["is_default"] = True
    path = accounts_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"accounts": out}, ensure_ascii=False, indent=2), encoding="utf-8")
    return out


# ------------------------------------------------------------------ SMTP

def _context() -> ssl.SSLContext:
    return ssl.create_default_context()


def _connect(account: dict) -> smtplib.SMTP:
    host, port = account["host"], int(account["port"])
    if account["protocol"] == "smtps":
        return smtplib.SMTP_SSL(host, port, timeout=TIMEOUT, context=_context())
    return smtplib.SMTP(host, port, timeout=TIMEOUT)


def _secure(server: smtplib.SMTP, account: dict) -> None:
    if account["protocol"] == "smtp":
        server.ehlo()
        server.starttls(context=_context())
        server.ehlo()


def _login(server: smtplib.SMTP, account: dict) -> None:
    if not account.get("username"):
        return
    server.login(account["username"], str(account.get("password") or ""))


def _describe(account: dict) -> str:
    label = PROTOCOLS.get(account.get("protocol", ""), account.get("protocol", ""))
    return f"{label} · {account.get('host')}:{account.get('port')}"


def _fail(error: Exception, account: dict) -> tuple[bool, str]:
    """把底层异常翻译成中文提示，不泄露密码。"""
    if isinstance(error, smtplib.SMTPAuthenticationError):
        return False, "认证失败：请核对用户名、密码或客户端专用授权码。"
    if isinstance(error, smtplib.SMTPNotSupportedError):
        return False, "服务器不支持该认证或加密方式，请改用其它协议或清空用户名跳过登录。"
    if isinstance(error, smtplib.SMTPResponseException):
        return False, f"服务器拒绝请求：{error.smtp_code} {error.smtp_error.decode('utf-8', 'ignore')}"
    if isinstance(error, socket.timeout):
        return False, f"连接超时（{TIMEOUT} 秒），请检查服务器地址、端口和网络。"
    if isinstance(error, socket.gaierror):
        return False, f"无法解析服务器地址：{error}"
    if isinstance(error, (smtplib.SMTPException, OSError)):
        return False, f"无法连接 SMTP 服务器：{error}（请检查地址、端口与网络）"
    return False, f"未知错误：{error}"


def test_connection(account: dict) -> tuple[bool, str]:
    """连接 SMTP 服务器并尝试登录，不发送任何邮件。"""
    try:
        server = _connect(account)
    except Exception as error:  # noqa: BLE001 - 统一转成可读提示
        return _fail(error, account)
    try:
        with server:
            server.ehlo()
            _secure(server, account)
            _login(server, account)
    except Exception as error:  # noqa: BLE001
        return _fail(error, account)
    note = ""
    if account.get("protocol") == "smtp_plain":
        note = "（当前为明文传输，仅建议在本地或内网中继使用）"
    return True, f"连接与认证成功：{_describe(account)}{note}"


_LINK_TOKEN = re.compile(
    r"click here to let us know:\s*(?P<hook>https?://[^\s<>\"']+)"
    r"|(?P<url>https?://[^\s<>\"']+)",
    re.I,
)


def _html_body(body: str) -> str:
    """把纯文本正文转为简单 HTML：钩子文字与普通网址都可点击。"""
    parts: list[str] = []
    pos = 0
    for match in _LINK_TOKEN.finditer(body):
        parts.append(html_lib.escape(body[pos:match.start()]))
        if match.group("hook"):
            url = html_lib.escape(match.group("hook"), quote=True)
            parts.append(f'<a href="{url}">click here to let us know</a>')
        else:
            raw = match.group("url")
            url = html_lib.escape(raw, quote=True)
            parts.append(f'<a href="{url}">{html_lib.escape(raw)}</a>')
        pos = match.end()
    parts.append(html_lib.escape(body[pos:]))
    text = "".join(parts).replace("\r\n", "\n").replace("\r", "\n").replace("\n", "<br>\n")
    return (
        '<!doctype html><html><head><meta charset="utf-8"></head>'
        "<body style=\"margin:0;padding:16px;font-family:-apple-system,BlinkMacSystemFont,"
        "'Segoe UI',Arial,sans-serif;font-size:15px;line-height:1.6;color:#1f2937\">"
        f"<div>{text}</div></body></html>"
    )


def build_message(account: dict, mail: dict) -> EmailMessage:
    message = EmailMessage()
    display = str(account.get("name") or account.get("email") or "").strip()
    try:
        message["From"] = formataddr((display, account["email"])) if display else account["email"]
    except Exception:  # noqa: BLE001 - 名字异常时退回纯邮箱
        message["From"] = account["email"]
    message["To"] = str(mail.get("recipient") or "").strip()
    subject = re.sub(r"[\r\n]+", " ", str(mail.get("subject") or "")).strip()
    message["Subject"] = subject
    body = str(mail.get("body") or "")
    message.set_content(body)
    if "http://" in body or "https://" in body:
        message.add_alternative(_html_body(body), subtype="html")
    return message


def send_message(account: dict, mail: dict) -> None:
    """用指定账号发送一封已批准的邮件；失败抛 MailSendError。"""
    recipient = str(mail.get("recipient") or "").strip()
    if not valid_email(recipient):
        raise MailSendError("收件邮箱无效，请先修正后再发送。")
    if not str(mail.get("subject") or "").strip() or not str(mail.get("body") or "").strip():
        raise MailSendError("邮件主题或正文为空，请先补全并重新批准。")
    try:
        server = _connect(account)
    except Exception as error:  # noqa: BLE001
        ok, message = _fail(error, account)
        raise MailSendError(message) from None
    try:
        with server:
            server.ehlo()
            _secure(server, account)
            _login(server, account)
            server.send_message(build_message(account, mail))
    except MailSendError:
        raise
    except Exception as error:  # noqa: BLE001
        ok, message = _fail(error, account)
        raise MailSendError(message) from None
