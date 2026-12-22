"""Keep pytest offline and isolate configuration before importing app modules."""
import socket
import tempfile

import pytest


def pytest_configure(config):
    data = tempfile.TemporaryDirectory(prefix="mapslead_pytest_")
    config.add_cleanup(data.cleanup)
    env = pytest.MonkeyPatch()
    config.add_cleanup(env.undo)
    env.setenv("MAPS_DATA_DIR", data.name)
    env.setenv("NO_PROXY", "*")
    for key in ("LLM_BASE_URL", "LLM_MODEL", "LLM_API_KEY", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        env.delenv(key, raising=False)
        env.delenv(key.lower(), raising=False)


@pytest.fixture(autouse=True)
def loopback_only(monkeypatch):
    resolve, connect, connect_ex = socket.getaddrinfo, socket.socket.connect, socket.socket.connect_ex

    def check(host):
        if isinstance(host, bytes):
            host = host.decode("ascii")
        if host not in ("localhost", "127.0.0.1", "::1"):
            pytest.fail("Non-loopback network access in offline test")

    def local_dns(host, *args, **kwargs):
        check(host)
        return resolve(host, *args, **kwargs)

    def local_connect(method):
        def guarded(sock, address):
            if sock.family in (socket.AF_INET, socket.AF_INET6):
                check(address[0])
            return method(sock, address)
        return guarded

    monkeypatch.setattr(socket, "getaddrinfo", local_dns)
    monkeypatch.setattr(socket.socket, "connect", local_connect(connect))
    monkeypatch.setattr(socket.socket, "connect_ex", local_connect(connect_ex))
