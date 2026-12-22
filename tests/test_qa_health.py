"""Exercise both Google health signals without opening network connections."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient


@pytest.mark.parametrize("direct", [False, True])
@pytest.mark.parametrize("proxy", [False, True])
def test_google_health_cache(monkeypatch, direct, proxy):
    from app import main

    direct_probe = Mock(return_value=direct)
    proxy_probe = Mock(return_value=proxy)
    monkeypatch.setattr(main, "_probe_google", direct_probe)
    monkeypatch.setattr(main, "_probe_google_proxy", proxy_probe)
    # Replace only main's clock, not the event loop's monotonic time.
    clock = Mock(return_value=1000.0)
    monkeypatch.setattr(main, "time", SimpleNamespace(monotonic=clock))
    client = TestClient(main.app)

    def check(expected_direct, expected_proxy, calls):
        response = client.get("/api/health")
        assert response.status_code == 200
        health = response.json()
        assert health["google_reachable"] is expected_direct
        assert health["google_proxy_reachable"] is expected_proxy
        assert direct_probe.call_count == proxy_probe.call_count == calls

    main.reset_google_cache()
    try:
        check(direct, proxy, 1)
        direct_probe.return_value = not direct
        proxy_probe.return_value = not proxy
        clock.return_value += 59
        check(direct, proxy, 1)
        clock.return_value += 2
        check(not direct, not proxy, 2)
        main.reset_google_cache()
        check(not direct, not proxy, 3)
    finally:
        main.reset_google_cache()
        client.close()
