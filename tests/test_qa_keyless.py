"""Exercise the default model without ever connecting to the preset host."""
import asyncio
import json

import httpx
import pytest


BASE = "http://10.210.33.99:8000/v1"
MODEL = "deepseek-v4.1-flash"
PLACE = {"name": "QA Cafe", "category": "Cafe"}


@pytest.fixture
def requests_seen(monkeypatch):
    requests = []

    def respond(request):
        requests.append(request)
        content = json.dumps({
            "industry": "模拟行业",
            "description": "模拟介绍",
            "positioning": "模拟定位",
            "ai_opportunities": ["机会一", "机会二", "机会三"],
        })
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    client = httpx.AsyncClient

    def mock_client(*args, **kwargs):
        kwargs.update(transport=httpx.MockTransport(respond), trust_env=False)
        return client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", mock_client)
    return requests


def test_keyless_default_analysis_and_probe(requests_seen, tmp_path, monkeypatch):
    from app import ai, config

    monkeypatch.setattr(config, "SETTINGS_PATH", tmp_path / "settings.json")
    settings = config.load_settings()
    assert settings["base_url"] == BASE and settings["model"] == MODEL and not settings["api_key"]
    result = asyncio.run(ai.analyze_company(PLACE.copy(), settings))
    assert result["analyzed_by"] == f"AI 大模型 · {MODEL}"
    assert result["industry"] == "模拟行业"
    assert len(requests_seen) == 1
    ok, message = asyncio.run(ai.test_llm(settings))
    assert ok, message
    assert len(requests_seen) == 2
    for request in requests_seen:
        assert request.method == "POST" and str(request.url) == BASE + "/chat/completions"
        assert json.loads(request.content)["model"] == MODEL
        assert "authorization" not in request.headers


@pytest.mark.parametrize("base,model", [
    ("https://api.openai.com/v1", "gpt-6.3-astra"),
    ("https://api.deepseek.com/v1", "deepseek-chat"),
    ("https://qa.invalid/v1", MODEL),
    (BASE + "/other", MODEL),
    (BASE, "other-model"),
])
def test_other_services_without_key_stay_local(base, model, requests_seen):
    from app import ai

    settings = {"base_url": base, "model": model, "api_key": ""}
    result = asyncio.run(ai.analyze_company(PLACE.copy(), settings))
    assert result["analyzed_by"] == "本地规则"
    ok, message = asyncio.run(ai.test_llm(settings))
    assert not ok and "本地规则" in message
    assert not requests_seen
