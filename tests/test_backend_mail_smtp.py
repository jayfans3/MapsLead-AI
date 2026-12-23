"""后端：用本机假 SMTP 服务器验证三种协议的连接、测试与发送。"""
from __future__ import annotations

import socket
import ssl
import subprocess
import threading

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

    def __init__(self, *, implicit_tls: bool = False, starttls: bool = False, cert=None) -> None:
        self.implicit_tls = implicit_tls
        self.starttls = starttls
        self.cert = cert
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
