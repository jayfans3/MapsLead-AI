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
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from email.message import EmailMessage
from email.utils import formataddr
from typing import Any

from . import config, mail_oauth

# 认证方式：password = 用户名+密码/授权码（基本认证）；oauth = Microsoft OAuth2（XOAUTH2）
AUTH_MODES: dict[str, str] = {
    "password": "密码 / 授权码",
    "oauth": "OAuth2（Outlook / Microsoft 365）",
}
# 协议：smtps = 隐式 SSL/TLS(465)；smtp = STARTTLS(587)；smtp_plain = 明文/本地中继(25)
PROTOCOLS: dict[str, str] = {
    "smtps": "SMTPS · SSL/TLS",
    "smtp": "SMTP · STARTTLS",
    "smtp_plain": "SMTP · 明文",
}
DEFAULT_PORTS: dict[str, int] = {"smtps": 465, "smtp": 587, "smtp_plain": 25}
# 常见组合，用于诊断"端口与协议不匹配"这类连不通的问题。
DIAG_COMBOS: tuple[tuple[str, int], ...] = (("smtps", 465), ("smtp", 587), ("smtp_plain", 25))
PORT_HINTS: dict[int, str] = {465: "SMTPS · SSL/TLS", 587: "SMTP · STARTTLS", 25: "SMTP · 明文"}
TIMEOUT = 20            # 单次 socket 读写的超时（秒）
CONNECT_TIMEOUT = 12    # 解析域名并连上任意一个地址的总预算（秒），不按地址个数累加
PER_ADDRESS_TIMEOUT = 4 # 单个地址的连接尝试上限（秒）
OVERALL_TIMEOUT = 30    # 一次测试或发送的总预算（秒），必须明显小于代理/Cloudflare 的 120 秒
PROBE_TIMEOUT = 8       # 单个诊断组合的预算（秒）；诊断并行执行，总耗时约等于它
MAX_ACCOUNTS = 20


class MailSendError(Exception):
    """对外可读的发送失败原因（不含账号密码）。"""


class Transcript:
    """SMTP 会话记录：只留协议层命令与服务器回应，隐藏凭据与邮件正文。

    smtplib 的调试输出会把 ``AUTH <base64>`` 与整封邮件正文一起打印出来，
    这里过滤掉正文、并把认证载荷替换成 ***，避免凭据或内容混进任务日志。
    """

    _AUTH = re.compile(r"(?i)\b(AUTH\s+[A-Za-z0-9\-]+)(\s+[A-Za-z0-9+/=]+)?")
    _COMMANDS = ("ehlo", "helo", "starttls", "auth", "mail from", "rcpt to",
                 "data", "quit", "noop", "rsets", "vrfy")

    def __init__(self) -> None:
        self.lines: list[str] = []

    def write(self, text: str) -> int:
        for raw in str(text).splitlines():
            line = raw.strip()
            if not line:
                continue
            if line.lower().startswith("send:"):
                command = line[5:].strip().strip("'\"").lower()
                if not command.startswith(self._COMMANDS):
                    continue  # 邮件正文等噪音，不记录
                line = self._AUTH.sub(r"\1 ***", line)
            self.lines.append(line)
        return len(text)

    def flush(self) -> None:
        return None

    def text(self, limit: int = 60) -> str:
        return "\n".join(self.lines[-limit:])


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
            "auth": account.get("auth", "password"),
            "auth_label": AUTH_MODES.get(account.get("auth", "password"), account.get("auth", "")),
            "protocol": account.get("protocol", "smtp"),
            "protocol_label": PROTOCOLS.get(account.get("protocol", "smtp"), account.get("protocol", "")),
            "host": account.get("host", ""),
            "port": int(account.get("port") or 0),
            "username": account.get("username", ""),
            "password_masked": _mask(str(account.get("password") or "")),
            "has_password": bool(account.get("password")),
            "oauth_client_id": account.get("oauth_client_id", ""),
            "oauth_tenant": account.get("oauth_tenant", ""),
            "oauth_authorized": (
                mail_oauth.authorized(account.get("id", ""))
                if account.get("auth", "password") == "oauth" else False
            ),
            "is_default": bool(account.get("is_default")),
        })
    return items


def normalize(data: dict, existing: dict | None = None) -> dict:
    """校验并补全账号字段。密码留空时沿用已保存的密码。"""
    data = dict(data or {})
    auth = str(data.get("auth") or "password").strip().lower()
    if auth not in AUTH_MODES:
        raise ValueError("不支持的认证方式，请选择密码/授权码或 OAuth2。")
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
    oauth_client_id = ""
    oauth_tenant = ""
    if auth == "oauth":
        oauth_client_id = str(data.get("oauth_client_id") or "").strip()
        if not oauth_client_id or len(oauth_client_id) > 128 or re.search(r"\s", oauth_client_id):
            raise ValueError("OAuth2 账号需要填写 Azure 应用的客户端 ID（Application (client) ID）。")
        oauth_tenant = str(data.get("oauth_tenant") or "").strip() or mail_oauth.DEFAULT_TENANT
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.\-]{0,62}", oauth_tenant):
            raise ValueError("OAuth 租户格式无效：留空（默认 common）或填写 consumers / organizations / 租户 ID。")
        # OAuth2 不使用密码：清掉遗留密码，XOAUTH2 的用户名恒为发件邮箱。
        password = ""
        username = email
    account_id = str(data.get("id") or "").strip() or str((existing or {}).get("id") or "") or secrets.token_hex(8)
    name = str(data.get("name") or "").strip() or email
    return {
        "id": account_id,
        "name": name,
        "email": email,
        "auth": auth,
        "protocol": protocol,
        "host": host,
        "port": port,
        "username": username,
        "password": password,
        "oauth_client_id": oauth_client_id,
        "oauth_tenant": oauth_tenant,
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
    # 账号被删除或从 OAuth2 切回密码登录时，清掉它的本地令牌，避免残留。
    keep_oauth = {a["id"] for a in out if a["auth"] == "oauth"}
    for account_id in set(existing) - keep_oauth:
        mail_oauth.clear_token(account_id)
    return out


# ------------------------------------------------------------------ SMTP

def _context() -> ssl.SSLContext:
    return ssl.create_default_context()


def _addresses(host: str, port: int) -> list[tuple]:
    """解析并排序地址：IPv4 在前、IPv6 在后，去重。

    很多服务器（包括本项目的线上机）没有可用 IPv6 出口，而邮件服务域名常同时返回
    多条 AAAA/A 记录；若按系统顺序逐个尝试，每个地址都会耗尽一次超时。
    """
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    ipv4: list[tuple] = []
    ipv6: list[tuple] = []
    seen: set[tuple] = set()
    for info in infos:
        family, _socktype, _proto, _canon, sockaddr = info
        key = (family, sockaddr)
        if key in seen:
            continue
        seen.add(key)
        if family == socket.AF_INET:
            ipv4.append(info)
        elif family == socket.AF_INET6:
            ipv6.append(info)
    return ipv4 + ipv6


def _connect_address(info: tuple, timeout: float) -> socket.socket:
    family, socktype, proto, _canon, sockaddr = info
    sock = socket.socket(family, socktype, proto)
    try:
        sock.settimeout(timeout)
        sock.connect(sockaddr)
    except OSError:
        sock.close()
        raise
    sock.settimeout(TIMEOUT)
    return sock


def _open_socket(host: str, port: int, deadline: float) -> socket.socket:
    """在总预算 deadline 内尝试解析出的地址（IPv4 优先），失败时快速返回。"""
    deadline = min(deadline, time.monotonic() + CONNECT_TIMEOUT)
    addresses = _addresses(host, port)
    if not addresses:
        raise socket.gaierror(f"无法解析服务器地址：{host}")
    last_error: OSError | None = None
    timed_out = False
    for info in addresses:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            timed_out = True
            break
        try:
            return _connect_address(info, min(remaining, PER_ADDRESS_TIMEOUT))
        except socket.timeout as error:
            last_error = error
            timed_out = True
        except OSError as error:
            last_error = error
    if timed_out:
        raise socket.timeout(f"连接超时（{CONNECT_TIMEOUT} 秒）")
    if last_error is not None:
        raise last_error
    raise socket.timeout(f"连接超时（{CONNECT_TIMEOUT} 秒）")


class _SMTP(smtplib.SMTP):
    """使用共享预算建连的 SMTP 客户端（保留原 hostname 供 TLS 校验）。"""

    def __init__(self, host: str, port: int, *, deadline: float,
                 transcript: Transcript | None = None) -> None:
        self._deadline = deadline
        self.transcript = transcript
        self.last_reply: tuple[int, bytes] | None = None
        super().__init__(host, port, timeout=TIMEOUT)

    def _enable_debug(self) -> None:
        """把调试输出接到会话记录：在读欢迎语之前打开，才能记录完整会话。"""
        if self.transcript is not None:
            self.set_debuglevel(1)

    def _print_debug(self, *args) -> None:
        # Python 3.12 的 smtplib 直接打印到 stderr，这里改写到会话记录。
        if self.transcript is not None:
            self.transcript.write(" ".join(str(item) for item in args) + "\n")
            return
        super()._print_debug(*args)

    def _get_socket(self, host: str, port: int, timeout):
        sock = _open_socket(host, port, self._deadline)
        self._enable_debug()
        return sock

    def getreply(self):
        """记住服务器的最后一条回应：断线时用于还原真实失败原因。"""
        code, message = super().getreply()
        self.last_reply = (code, message)
        return code, message


class _SMTP_SSL(smtplib.SMTP_SSL):
    def __init__(self, host: str, port: int, *, deadline: float,
                 context: ssl.SSLContext, transcript: Transcript | None = None) -> None:
        self._deadline = deadline
        self.transcript = transcript
        self.last_reply: tuple[int, bytes] | None = None
        super().__init__(host, port, timeout=TIMEOUT, context=context)

    def _enable_debug(self) -> None:
        if self.transcript is not None:
            self.set_debuglevel(1)

    def _print_debug(self, *args) -> None:
        if self.transcript is not None:
            self.transcript.write(" ".join(str(item) for item in args) + "\n")
            return
        super()._print_debug(*args)

    def _get_socket(self, host: str, port: int, timeout):
        sock = _open_socket(host, port, self._deadline)
        self._enable_debug()
        remaining = self._deadline - time.monotonic()
        if remaining <= 0:
            sock.close()
            raise socket.timeout(f"操作超时（{OVERALL_TIMEOUT} 秒）")
        sock.settimeout(min(TIMEOUT, remaining))
        return self.context.wrap_socket(sock, server_hostname=self._host)

    def getreply(self):
        code, message = super().getreply()
        self.last_reply = (code, message)
        return code, message


def _arm(server: smtplib.SMTP, deadline: float) -> None:
    """把剩余预算写到当前 socket，避免多步往返累计超过 OVERALL_TIMEOUT。"""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise socket.timeout(f"操作超时（{OVERALL_TIMEOUT} 秒）")
    sock = getattr(server, "sock", None)
    if sock is not None:
        sock.settimeout(min(TIMEOUT, remaining))


def _connect(account: dict, deadline: float | None = None,
             transcript: Transcript | None = None) -> smtplib.SMTP:
    host, port = account["host"], int(account["port"])
    deadline = deadline if deadline is not None else time.monotonic() + OVERALL_TIMEOUT
    if account["protocol"] == "smtps":
        return _SMTP_SSL(host, port, deadline=deadline, context=_context(),
                         transcript=transcript)
    return _SMTP(host, port, deadline=deadline, transcript=transcript)


def _secure(server: smtplib.SMTP, account: dict, deadline: float | None = None) -> None:
    if account["protocol"] == "smtp":
        if deadline is not None:
            _arm(server, deadline)
        server.ehlo()
        if deadline is not None:
            _arm(server, deadline)
        server.starttls(context=_context())
        if deadline is not None:
            _arm(server, deadline)
        server.ehlo()


def _is_oauth(account: dict) -> bool:
    return str(account.get("auth") or "password") == "oauth"


def _oauth_ready(account: dict) -> str:
    """OAuth2 账号前置检查：未授权时返回可读提示（空串表示已授权）。"""
    if not mail_oauth.authorized(str(account.get("id") or "")):
        return "尚未完成 OAuth 授权：请先在设置中点击「授权 Outlook 账号」并完成微软登录授权。"
    return ""


def _auth_password(server: smtplib.SMTP, username: str, password: str) -> None:
    """只用一种认证机制登录，保留服务器真实的失败原因。

    Python 3.12 的 ``smtplib.login()`` 在失败后会依次尝试服务器公布的每种机制
    （PLAIN 被拒 → 再试 LOGIN），而 Gmail 在第一次 AUTH 被拒后会直接断开连接，
    于是真正的 "535 认证失败" 被掩盖成 "Connection unexpectedly closed"。
    这里固定只用一种机制，让 5xx 的真实原因原样冒出来。
    """
    advertised = str(server.esmtp_features.get("auth", "")).split()
    if "PLAIN" in advertised:
        mechanism, initial_response_ok = "PLAIN", True
    elif "LOGIN" in advertised:
        mechanism, initial_response_ok = "LOGIN", False
    elif advertised:
        mechanism, initial_response_ok = advertised[0], True
    else:
        raise smtplib.SMTPNotSupportedError(
            "服务器未公布可用的认证方式，请确认该邮箱是否支持 SMTP 登录。")
    step = {"n": 0}

    def answer(challenge=None):
        # smtplib.auth 会自行 base64，这里给原文。
        if mechanism == "PLAIN":
            return "\0" + username + "\0" + password
        if mechanism == "LOGIN":
            step["n"] += 1
            return username if step["n"] == 1 else password
        return password

    server.auth(mechanism, answer, initial_response_ok=initial_response_ok)


def _login(server: smtplib.SMTP, account: dict) -> None:
    if _is_oauth(account):
        token = mail_oauth.get_access_token(account)
        raw = mail_oauth.xoauth2_raw(account.get("username") or account["email"], token)

        def answer(challenge=None):
            # smtplib.auth 会对返回值自行 base64；首次给 XOAUTH2 原文，334 错误挑战回空行
            return raw if challenge is None else ""

        server.auth("XOAUTH2", answer)
        return
    if not account.get("username"):
        return
    username = str(account["username"])
    password = str(account.get("password") or "")
    try:
        _auth_password(server, username, password)
    except smtplib.SMTPServerDisconnected:
        # 有些服务器在认证被拒后直接断线：用最后一条回应还原成认证错误。
        reply = getattr(server, "last_reply", None)
        if reply and int(reply[0]) >= 500:
            raise smtplib.SMTPAuthenticationError(reply[0], reply[1]) from None
        raise


def _describe(account: dict) -> str:
    label = PROTOCOLS.get(account.get("protocol", ""), account.get("protocol", ""))
    return f"{label} · {account.get('host')}:{account.get('port')}"


def _fail(error: Exception, account: dict) -> tuple[bool, str]:
    """把底层异常翻译成中文提示，不泄露密码。"""
    if isinstance(error, mail_oauth.OAuthError):
        return False, str(error)
    if isinstance(error, smtplib.SMTPAuthenticationError):
        raw = error.smtp_error or b""
        text = raw.decode("utf-8", "ignore") if isinstance(raw, bytes) else str(raw)
        detail = text.lower()
        # 服务器原文可能很长（带帮助链接），只保留第一行并截断。
        first_line = " ".join(text.strip().splitlines()[:1]).strip()
        server_note = f"（服务器返回：{first_line[:120]}）" if first_line else ""
        if _is_oauth(account):
            if "smtpclientauthentication is disabled" in detail:
                return False, ("认证失败：该邮箱的 SMTP 提交已被禁用（SmtpClientAuthentication is disabled），"
                               "需由邮箱管理员启用 SMTP AUTH，或改用其它发件邮箱。")
            return False, ("OAuth2 认证被 SMTP 服务器拒绝：请确认授权的 Microsoft 账号与发件邮箱一致，"
                           "Azure 应用已添加 https://outlook.office.com/SMTP.Send 委托权限，"
                           "并在设置中重新点击「授权 Outlook 账号」。")
        if "basic authentication is disabled" in detail or "basic auth" in detail:
            host = str(account.get("host") or "").lower()
            if any(key in host for key in ("outlook", "office365", "hotmail", "live.com", "onmicrosoft")):
                return False, ("认证失败：Outlook / Microsoft 365 已禁用基本认证（密码登录），"
                               "应用密码同样会被服务器拒绝；请改填支持授权码/应用专用密码的邮箱"
                               "（如 Gmail、QQ 邮箱），或接入 OAuth2。")
            return False, ("认证失败：该邮箱服务器已禁用基本认证（密码登录），"
                           "请改用 OAuth2，或换用支持应用专用密码/授权码的 SMTP 邮箱。")
        host = str(account.get("host") or "").lower()
        if "gmail" in host or "google" in host:
            return False, ("认证失败：Gmail 只接受「应用专用密码（App Password）」，"
                           "不能使用 Google 账号登录密码——请在 Google 账号 → 安全 →"
                           "应用专用密码生成 16 位授权码后填入；用户名填完整邮箱地址，"
                           "并确认该邮箱已开启 IMAP/SMTP。" + server_note)
        if any(key in host for key in ("qq.com", "foxmail", "163.com", "126.com", "sina.com", "yeah.net")):
            return False, ("认证失败：请使用邮箱服务商提供的「授权码」而不是登录密码"
                           "（QQ 邮箱需在 设置 → 账户 → POP3/SMTP 服务 开启并生成授权码），"
                           "用户名填完整邮箱地址。" + server_note)
        return False, ("认证失败：请核对用户名（通常为完整邮箱地址）、密码或客户端专用授权码。"
                       + server_note)
    if isinstance(error, smtplib.SMTPNotSupportedError):
        return False, "服务器不支持该认证或加密方式，请改用其它协议或清空用户名跳过登录。"
    if isinstance(error, smtplib.SMTPResponseException):
        return False, f"服务器拒绝请求：{error.smtp_code} {error.smtp_error.decode('utf-8', 'ignore')}"
    if isinstance(error, (socket.timeout, TimeoutError)):
        if "操作超时" in str(error):
            return False, f"SMTP 响应超时（总预算 {OVERALL_TIMEOUT} 秒），请检查服务器地址、端口和网络。"
        return False, f"连接超时（{CONNECT_TIMEOUT} 秒），请检查服务器地址、端口和网络。"
    if isinstance(error, smtplib.SMTPServerDisconnected) and "timed out" in str(error).lower():
        return False, f"SMTP 响应超时（总预算 {OVERALL_TIMEOUT} 秒），请检查服务器地址、端口和网络。"
    if isinstance(error, smtplib.SMTPServerDisconnected):
        # 服务器接受了连接却在应答前关闭：端口与协议不匹配时最典型；
        # 也可能是认证被拒后服务商直接断线（此时服务器尚未给出 5xx）。
        port = int(account.get("port") or 0)
        hint = PORT_HINTS.get(port)
        tail = f"（端口 {port} 通常配 {hint}）" if hint else ""
        return False, (
            f"服务器在应答前关闭了连接{tail}：常见原因是端口与协议不匹配"
            f"（465 用 SMTPS、587 用 STARTTLS、25 用明文），"
            f"或服务商/网络拦截了 SMTP；若端口协议无误，多半是账号或授权码被拒后"
            f"服务器直接断线；点「诊断」可看同一主机其它端口是否可用。"
        )
    if isinstance(error, ssl.SSLError):
        detail = str(error)
        if "WRONG_VERSION_NUMBER" in detail:
            return False, ("TLS 握手失败：该端口不是 TLS 端口（465 用 SMTPS、587 用 STARTTLS），请改协议或端口。")
        if "CERTIFICATE_VERIFY_FAILED" in detail:
            return False, "TLS 证书校验失败：该端口可能不是目标 SMTP 服务器，或连接被中间设备劫持。"
        return False, f"TLS 握手失败：{detail}"
    if isinstance(error, socket.gaierror):
        return False, f"无法解析服务器地址：{error}"
    if isinstance(error, ConnectionResetError):
        return False, ("连接被重置：常见于出口 IP 被服务商拒收，或网络/防火墙拦截了 SMTP 端口；"
                       "可改用其它发件邮箱，或为该账号配置代理。")
    if isinstance(error, ConnectionRefusedError):
        return False, ("连接被拒绝：端口上没有服务在监听——请核对端口与协议"
                       "（465 用 SMTPS、587 用 STARTTLS、25 用明文），"
                       "确认服务商开放了该端口；点「诊断」可看同一主机其它端口是否可用。")
    if isinstance(error, (smtplib.SMTPException, OSError)):
        return False, f"无法连接 SMTP 服务器：{error}（请检查地址、端口与网络）"
    return False, f"未知错误：{error}"


# ------------------------------------------------------------------ 诊断

def probe_combination(account: dict, protocol: str, port: int) -> dict:
    """只做 TCP + TLS + EHLO 握手，不登录、不发信。

    用来区分"服务器/网络不通"与"端口与协议不匹配"：握手成功即说明该组合可用，
    认证是否通过由正常的测试连接负责。
    """
    probe = dict(account, protocol=protocol, port=port)
    deadline = time.monotonic() + PROBE_TIMEOUT
    try:
        server = _connect(probe, deadline)
    except Exception as error:  # noqa: BLE001
        _ok, message = _fail(error, probe)
        return {"protocol": protocol, "port": port, "ok": False, "message": message}
    try:
        with server:
            _arm(server, deadline)
            server.ehlo()
            if protocol == "smtp":
                _secure(server, probe, deadline)
                server.ehlo()
    except Exception as error:  # noqa: BLE001
        _ok, message = _fail(error, probe)
        return {"protocol": protocol, "port": port, "ok": False, "message": message}
    return {"protocol": protocol, "port": port, "ok": True,
            "message": f"{PROTOCOLS[protocol]} · {port} 握手正常"}


def diagnose_account(account: dict) -> dict:
    """在同一主机上并行试常见端口/协议组合，给出可用的组合建议。"""
    current = (str(account.get("protocol") or "smtp"), int(account.get("port") or 0))
    combos = [current]
    for protocol, port in DIAG_COMBOS:
        if (protocol, port) not in combos:
            combos.append((protocol, port))
    results: list[dict] = []
    with ThreadPoolExecutor(max_workers=len(combos)) as pool:
        futures = {pool.submit(probe_combination, account, p, port): (p, port) for p, port in combos}
        for future in as_completed(futures):
            protocol, port = futures[future]
            try:
                results.append(future.result())
            except Exception as error:  # noqa: BLE001
                results.append({"protocol": protocol, "port": port, "ok": False,
                                "message": f"诊断异常：{error}"})
    order = {combo: index for index, combo in enumerate(combos)}
    results.sort(key=lambda item: order[(item["protocol"], item["port"])])
    # 只推荐与当前不同的组合；加密优先，其次端口。
    working = [item for item in results
               if item["ok"] and (item["protocol"], item["port"]) != current]
    working.sort(key=lambda item: ({"smtps": 0, "smtp": 1, "smtp_plain": 2}[item["protocol"]], item["port"]))
    advice = None
    if working:
        best = working[0]
        advice = {"protocol": best["protocol"], "port": best["port"],
                  "label": f"{PROTOCOLS[best['protocol']]} · {best['port']}"}
    return {"host": account.get("host", ""),
            "current": {"protocol": current[0], "port": current[1]},
            "results": results, "advice": advice}


def test_connection(account: dict, transcript: Transcript | None = None) -> tuple[bool, str]:
    """连接 SMTP 服务器并尝试登录，不发送任何邮件。"""
    if _is_oauth(account):
        problem = _oauth_ready(account)
        if problem:
            return False, problem
    deadline = time.monotonic() + OVERALL_TIMEOUT
    try:
        server = _connect(account, deadline, transcript=transcript)
    except Exception as error:  # noqa: BLE001 - 统一转成可读提示
        return _fail(error, account)
    try:
        with server:
            _arm(server, deadline)
            server.ehlo()
            _secure(server, account, deadline)
            _arm(server, deadline)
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


def send_message(account: dict, mail: dict, transcript: Transcript | None = None) -> None:
    """用指定账号发送一封已批准的邮件；失败抛 MailSendError。

    传入 transcript 可记录 SMTP 会话（协议命令与服务器回应，不含凭据与正文）。
    """
    recipient = str(mail.get("recipient") or "").strip()
    if not valid_email(recipient):
        raise MailSendError("收件邮箱无效，请先修正后再发送。")
    if not str(mail.get("subject") or "").strip() or not str(mail.get("body") or "").strip():
        raise MailSendError("邮件主题或正文为空，请先补全并重新批准。")
    if _is_oauth(account):
        problem = _oauth_ready(account)
        if problem:
            raise MailSendError(problem)
    deadline = time.monotonic() + OVERALL_TIMEOUT
    try:
        server = _connect(account, deadline, transcript=transcript)
    except Exception as error:  # noqa: BLE001
        ok, message = _fail(error, account)
        raise MailSendError(message) from None
    try:
        with server:
            _arm(server, deadline)
            server.ehlo()
            _secure(server, account, deadline)
            _arm(server, deadline)
            _login(server, account)
            _arm(server, deadline)
            server.send_message(build_message(account, mail))
    except MailSendError:
        raise
    except Exception as error:  # noqa: BLE001
        ok, message = _fail(error, account)
        raise MailSendError(message) from None
