"""Transport contracts with fake credentials and no network."""

import json

import httpx
import pytest

from portfolio.provider import GigaProvider
from portfolio.transports import GigaOAuth


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch):
    for key in (
        "LLM_MODE",
        "LLM_API_KEY",
        "LLM_MODEL",
        "OPENROUTER_API_KEY",
        "OPENROUTER_MODEL",
        "GIGACHAT_CREDENTIALS",
        "GIGACHAT_AUTH_KEY",
        "GIGACHAT_CLOUD_KEY",
        "EMBEDDING_BACKEND",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("EMBEDDING_BACKEND", "local")


def test_openrouter_selection_preserves_model(monkeypatch):
    monkeypatch.setenv("LLM_MODE", "openrouter")
    monkeypatch.setenv("LLM_API_KEY", "fake-router-key")
    monkeypatch.setenv("LLM_MODEL", "vendor/model")
    monkeypatch.setenv("LLM_BASE_URL", "https://openrouter.ai/api/v1")
    provider = GigaProvider(lambda e: None)
    assert provider.mode == "openrouter" and provider.model == "vendor/model"
    assert str(provider.client.base_url) == "https://openrouter.ai/api/v1/"
    provider.close()


def test_direct_giga_auth_refreshes_without_leaking_basic_key():
    requests = []
    clock = [1_700_000_000.0]
    issues = [0]

    def oauth(request):
        requests.append(request)
        assert request.headers["Authorization"] == "Basic fake-basic"
        assert b"scope=GIGACHAT_API_PERS" in request.content
        issues[0] += 1
        return httpx.Response(
            200,
            json={
                "access_token": "access-" + str(issues[0]),
                "expires_at": int((clock[0] + 1800) * 1000),
            },
        )

    auth_client = httpx.Client(transport=httpx.MockTransport(oauth))
    auth = GigaOAuth(
        "fake-basic",
        "GIGACHAT_API_PERS",
        auth_client,
        "https://auth.example/oauth",
        clock=lambda: clock[0],
    )
    sent = []

    def api(request):
        sent.append(request.headers["Authorization"])
        return httpx.Response(200, json={})

    with httpx.Client(auth=auth, transport=httpx.MockTransport(api)) as client:
        client.get("https://api.example/v1/models")
        client.get("https://api.example/v1/models")
        assert issues[0] == 1
        clock[0] += 1800
        client.get("https://api.example/v1/models")
    assert issues[0] == 2 and sent == ["Bearer access-1", "Bearer access-1", "Bearer access-2"]
    auth_client.close()


def test_gigachat_and_cloudru_are_distinct(monkeypatch):
    monkeypatch.setenv("GIGACHAT_CLOUD_KEY", "Y2xpZW50OnNlY3JldA==")
    monkeypatch.setenv("GIGACHAT_MODEL", "GigaChat/GigaChat-2-Max")
    direct = GigaProvider(lambda e: None, mode="gigachat")
    assert (
        direct.model == "GigaChat-2-Max"
        and str(direct.client.base_url) == "https://api.giga.chat/v1/"
    )
    direct.close()
    monkeypatch.setenv("GIGACHAT_CLOUD_KEY", "fake-cloud-key")
    cloud = GigaProvider(lambda e: None, mode="cloudru")
    assert cloud.model == "GigaChat/GigaChat-2-Max" and cloud.available
    cloud.close()


def test_month_only_dates_are_rejected_before_execution():
    from portfolio.contracts import WindowAction

    with pytest.raises(ValueError):
        WindowAction(type="window", period_from="2026-01")
    assert WindowAction(type="window", period_from="2026-01-01").period_from == "2026-01-01"


def test_sample_wire_is_closed_and_accepts_single_json_fence(monkeypatch):
    from openai import OpenAI

    from portfolio.mvp_contracts import SampleRequest

    monkeypatch.setenv("LLM_API_KEY", "fake-key")
    monkeypatch.setenv("LLM_MODEL", "vendor/model")
    events = []
    requests = []

    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        value = {
            "snapshot_id": None,
            "actions": [],
            "source": "loans",
            "columns": ["loan_id", "score", "channel"],
            "limit": 7,
        }
        return httpx.Response(
            200,
            json={
                "id": "test",
                "object": "chat.completion",
                "created": 0,
                "model": "vendor/model",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {
                            "role": "assistant",
                            "content": chr(96) * 3
                            + "json\n"
                            + json.dumps(value)
                            + "\n"
                            + chr(96) * 3,
                        },
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
            },
        )

    provider = GigaProvider(events.append, mode="openrouter")
    provider.client.close()
    provider.client = OpenAI(
        api_key="fake-key",
        base_url="https://example.test/v1",
        http_client=httpx.Client(transport=httpx.MockTransport(respond)),
    )
    value = provider._call_once(
        {"_request_kind": "sample", "message": "sample 7", "_context": {}},
        SampleRequest,
        "parameters_sample",
    )
    assert value.limit == 7 and value.actions == []
    schema = json.loads(requests[0]["messages"][0]["content"].split("Схема ответа: ", 1)[1])
    assert {"limit", "columns", "source", "actions"} <= set(schema["required"])
    assert {
        r["$ref"].split("/")[-1] for r in schema["properties"]["actions"]["items"]["oneOf"]
    } == {"FilterAction", "WindowAction"}
    assert requests[0]["reasoning"] == {"enabled": False}
    assert all("fake-key" not in json.dumps(e) for e in events)
    provider.close()


def test_free_route_pacing_counts_retries_without_real_sleep():
    from portfolio.transports import RequestPacer

    clock = [0.0]
    waited = []

    def sleep(delay):
        waited.append(delay)
        clock[0] += delay

    pacer = RequestPacer(3.2, clock=lambda: clock[0], sleep=sleep)
    pacer(None)
    clock[0] += 1
    pacer(None)
    pacer(None)
    assert waited == pytest.approx([2.2, 3.2])


def test_giga_reissues_token_once_after_unauthorized():
    issued = []
    sent = []

    def oauth(request):
        issued.append(True)
        return httpx.Response(
            200, json={"access_token": str(len(issued)), "expires_at": 2_000_000_000}
        )

    def api(request):
        sent.append(request.headers["Authorization"])
        return httpx.Response(401 if len(sent) == 1 else 200, json={})

    with httpx.Client(transport=httpx.MockTransport(oauth)) as issuer:
        auth = GigaOAuth("fake-basic", "GIGACHAT_API_PERS", issuer, "https://auth.example/oauth")
        with httpx.Client(auth=auth, transport=httpx.MockTransport(api)) as client:
            response = client.get("https://api.example/v1/models")
    assert response.status_code == 200
    assert sent == ["Bearer 1", "Bearer 2"]
    assert len(issued) == 2
