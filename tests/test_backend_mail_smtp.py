"""后端：用本机假 SMTP 服务器验证三种协议的连接、测试与发送。"""
from __future__ import annotations

import socket
import smtplib
import ssl
import subprocess
import threading
import time

import pytest

from app import mail_accounts


# ------------------------------------------------------------------ 假 SMTP 服务器

class LineReader:
    def __init__(self, sock: socket.socket) -> None:
        self.sock = sock
        self.buf = b""

    def readline(self) -> bytes:
        while b"\r\n" not in self.buf:
            try:
                chunk = self.sock.recv(4096)
            except (socket.timeout, OSError):
                return b""
            if not chunk:
                return b""
            self.buf += chunk
        line, _, self.buf = self.buf.partition(b"\r\n")
        return line + b"\r\n"


class FakeSMTP:
    """最小 SMTP 服务器：支持明文、STARTTLS 和隐式 TLS，并记录收到的邮件。"""

    def __init__(self, *, implicit_tls: bool = False, starttls: bool = False, cert=None,
                 auth_reply: bytes | None = None, close_after_auth: bool = False) -> None:
        self.implicit_tls = implicit_tls
        self.starttls = starttls
        self.cert = cert
        self.auth_reply = auth_reply
        self.close_after_auth = close_after_auth
        self.messages: list[str] = []
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(1)
        self.sock.settimeout(0.5)
        self.port = self.sock.getsockname()[1]
        self._stop = False
        self._thread = threading.Thread(target=self._serve, daemon=True)

    def __enter__(self) -> "FakeSMTP":
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self._stop = True
        try:
            self.sock.close()
        except OSError:
            pass
        self._thread.join(timeout=5)

    def _server_context(self) -> ssl.SSLContext:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        cert, key = self.cert
        context.load_cert_chain(cert, key)
        return context

    def _serve(self) -> None:
        # 连续接受连接：测试与发送会各用一次会话。
        while not self._stop:
            try:
                conn, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            try:
                if self.implicit_tls:
                    conn = self._server_context().wrap_socket(conn, server_side=True)
                self._session(conn)
            except Exception:  # noqa: BLE001 - 测试用服务器，异常即代表用例失败
                pass
            finally:
                try:
                    conn.close()
                except OSError:
                    pass

    def _session(self, conn: socket.socket) -> None:
        conn.settimeout(3)
        reader = LineReader(conn)
        conn.sendall(b"220 fake ESMTP\r\n")
        data_mode = False
        buffer: list[bytes] = []
        while True:
            line = reader.readline()
            if not line:
                break
            if data_mode:
                if line.strip() == b".":
                    data_mode = False
                    self.messages.append(b"".join(buffer).decode("utf-8", "replace"))
                    buffer = []
                    conn.sendall(b"250 OK\r\n")
                else:
                    buffer.append(line)
                continue
            command = line.strip().upper()
            if command.startswith(b"EHLO"):
                if self.starttls:
                    conn.sendall(b"250-fake\r\n250-STARTTLS\r\n250-SIZE 1000000\r\n250 HELP\r\n")
                elif self.auth_reply is not None:
                    conn.sendall(b"250-fake\r\n250-AUTH PLAIN\r\n250-SIZE 1000000\r\n250 HELP\r\n")
                else:
                    conn.sendall(b"250-fake\r\n250-SIZE 1000000\r\n250 HELP\r\n")
            elif command.startswith(b"HELO"):
                conn.sendall(b"250 fake\r\n")
            elif command.startswith(b"STARTTLS"):
                if not self.starttls:
                    conn.sendall(b"454 TLS not available\r\n")
                else:
                    conn.sendall(b"220 Ready to start TLS\r\n")
                    conn = self._server_context().wrap_socket(conn, server_side=True)
                    reader = LineReader(conn)
            elif command.startswith(b"AUTH"):
                if self.auth_reply is None:
                    conn.sendall(b"502 AUTH not supported\r\n")
                else:
                    conn.sendall(self.auth_reply)
                    if self.close_after_auth:
                        break  # Gmail 式的行为：认证被拒后直接断开连接
            elif command.startswith((b"MAIL", b"RCPT")):
                conn.sendall(b"250 OK\r\n")
            elif command.startswith(b"DATA"):
                data_mode = True
                conn.sendall(b"354 End data with <CR><LF>.<CR><LF>\r\n")
            elif command.startswith(b"QUIT"):
                conn.sendall(b"221 Bye\r\n")
                break
            else:
                conn.sendall(b"250 OK\r\n")


@pytest.fixture
def cert(tmp_path):
    certfile = tmp_path / "cert.pem"
    keyfile = tmp_path / "key.pem"
    result = subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-keyout", str(keyfile),
         "-out", str(certfile), "-days", "1", "-nodes", "-subj", "/CN=localhost"],
        capture_output=True,
    )
    if result.returncode != 0:
        pytest.skip("openssl 不可用，跳过 TLS 用例")
    return str(certfile), str(keyfile)


@pytest.fixture
def relaxed_tls(monkeypatch):
    # 自签证书无法通过系统信任校验，测试里放开校验，仅验证协议握手流程。
    monkeypatch.setattr(mail_accounts, "_context", lambda: ssl._create_unverified_context())


MAIL = {
    "recipient": "desk@atlasdental.test",
    "subject": "An AI assistant for your clinic",
    "body": "Hello,\n\nWould you be open to a 15-minute demo?\n\nBest regards,\nSales",
}


def account(server: FakeSMTP, protocol: str) -> dict:
    return {
        "id": "test", "name": "销售邮箱", "email": "sales@example.com",
        "protocol": protocol, "host": "127.0.0.1", "port": server.port,
        "username": "", "password": "", "is_default": True,
    }


# ------------------------------------------------------------------ 用例

def test_plain_smtp_sends_message():
    with FakeSMTP() as server:
        cfg = account(server, "smtp_plain")
        ok, message = mail_accounts.test_connection(cfg)
        assert ok is True, message
        mail_accounts.send_message(cfg, MAIL)
    assert len(server.messages) == 1
    body = server.messages[0]
    assert "To: desk@atlasdental.test" in body
    assert "Subject: An AI assistant for your clinic" in body
    assert "Would you be open to a 15-minute demo?" in body


def test_starttls_sends_message(cert, relaxed_tls):
    with FakeSMTP(starttls=True, cert=cert) as server:
        cfg = account(server, "smtp")
        ok, message = mail_accounts.test_connection(cfg)
        assert ok is True, message
        mail_accounts.send_message(cfg, MAIL)
    assert len(server.messages) == 1
    assert "Subject: An AI assistant for your clinic" in server.messages[0]


def test_implicit_tls_sends_message(cert, relaxed_tls):
    with FakeSMTP(implicit_tls=True, cert=cert) as server:
        cfg = account(server, "smtps")
        ok, message = mail_accounts.test_connection(cfg)
        assert ok is True, message
        mail_accounts.send_message(cfg, MAIL)
    assert len(server.messages) == 1
    assert "Subject: An AI assistant for your clinic" in server.messages[0]


def test_wrong_port_reports_readable_error():
    with FakeSMTP() as server:
        cfg = account(server, "smtp_plain")
        cfg["port"] = server.port + 1
        ok, message = mail_accounts.test_connection(cfg)
    assert ok is False
    assert "连接" in message or "拒绝" in message


def test_invalid_recipient_is_rejected_before_sending():
    with FakeSMTP() as server:
        cfg = account(server, "smtp_plain")
        with pytest.raises(mail_accounts.MailSendError):
            mail_accounts.send_message(cfg, dict(MAIL, recipient="not-an-email"))
    assert server.messages == []


# ------------------------------------------------------------------ 连接超时与错误提示

def test_addresses_put_ipv4_first_and_dedupe(monkeypatch):
    infos = [
        (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2001:db8::1", 465, 0, 0)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.1", 465)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.1", 465)),
        (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2001:db8::1", 465, 0, 0)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.2", 465)),
    ]
    monkeypatch.setattr(mail_accounts.socket, "getaddrinfo", lambda *a, **k: infos)
    ordered = mail_accounts._addresses("smtp.example.com", 465)
    assert [item[4][0] for item in ordered] == ["192.0.2.1", "192.0.2.2", "2001:db8::1"]


def test_connect_budget_is_shared_across_addresses(monkeypatch):
    infos = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (f"192.0.2.{i}", 465)) for i in range(8)]
    monkeypatch.setattr(mail_accounts, "_addresses", lambda host, port: infos)
    calls = []

    def fake_connect(info, timeout):
        calls.append((info[4][0], timeout))
        time.sleep(timeout)
        raise socket.timeout("timed out")

    monkeypatch.setattr(mail_accounts, "_connect_address", fake_connect)
    monkeypatch.setattr(mail_accounts, "PER_ADDRESS_TIMEOUT", 0.05)
    monkeypatch.setattr(mail_accounts, "CONNECT_TIMEOUT", 0.12)
    started = time.monotonic()
    with pytest.raises(socket.timeout) as excinfo:
        mail_accounts._open_socket("smtp.example.com", 465, time.monotonic() + 0.12)
    elapsed = time.monotonic() - started
    assert "连接超时" in str(excinfo.value)
    assert len(calls) < 8  # 预算耗尽后不再对每个地址各等一次完整超时
    assert elapsed < 0.4


def test_hanging_server_returns_timeout_within_budget(monkeypatch):
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]
    monkeypatch.setattr(mail_accounts, "TIMEOUT", 0.15)
    monkeypatch.setattr(mail_accounts, "CONNECT_TIMEOUT", 0.5)
    monkeypatch.setattr(mail_accounts, "PER_ADDRESS_TIMEOUT", 0.5)
    monkeypatch.setattr(mail_accounts, "OVERALL_TIMEOUT", 0.4)
    cfg = {"id": "t", "name": "t", "email": "t@example.com", "protocol": "smtp_plain",
           "host": "127.0.0.1", "port": port, "username": "", "password": ""}
    started = time.monotonic()
    try:
        ok, message = mail_accounts.test_connection(cfg)
    finally:
        listener.close()
    assert ok is False and "超时" in message
    assert time.monotonic() - started < 2


def test_basic_auth_disabled_is_reported_clearly():
    error = smtplib.SMTPAuthenticationError(
        535, b"5.7.139 Authentication unsuccessful, basic authentication is disabled.")
    ok, message = mail_accounts._fail(error, {})
    assert ok is False
    assert "基本认证" in message and "OAuth2" in message


# ------------------------------------------------------------------ 认证与会话记录

def test_auth_rejection_is_reported_even_when_server_closes_connection():
    """Gmail 在 AUTH 被拒后会直接断线，真正的 535 不能被掩盖成连接错误。"""
    with FakeSMTP(auth_reply=b"535 5.7.8 Username and Password not accepted\r\n",
                  close_after_auth=True) as server:
        cfg = account(server, "smtp_plain")
        cfg["username"] = "sales@example.com"
        cfg["password"] = "wrong-password"
        ok, message = mail_accounts.test_connection(cfg)
    assert ok is False
    assert "认证失败" in message
    assert "Username and Password not accepted" in message


def test_transcript_records_protocol_but_hides_credentials_and_body():
    with FakeSMTP(auth_reply=b"235 ok\r\n") as server:
        cfg = account(server, "smtp_plain")
        cfg["username"] = "sales@example.com"
        cfg["password"] = "secret-123"
        transcript = mail_accounts.Transcript()
        mail_accounts.send_message(cfg, MAIL, transcript)
    text = transcript.text()
    assert "AUTH PLAIN ***" in text
    assert "secret-123" not in text
    assert "Would you be open to a 15-minute demo?" not in text
    assert "rcpt to" in text.lower()
    assert "250" in text


def test_diagnose_lists_common_port_combinations():
    with FakeSMTP() as server:
        cfg = account(server, "smtp_plain")
        cfg["port"] = server.port + 1
        report = mail_accounts.diagnose_account(cfg)
    ports = {item["port"] for item in report["results"]}
    assert {465, 587, 25} <= ports
    assert report["current"]["port"] == server.port + 1
    assert report["advice"] is None or "protocol" in report["advice"]
