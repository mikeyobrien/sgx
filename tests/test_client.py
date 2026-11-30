# ABOUTME: Tests for the xAI Responses API client (payloads, parsing, retries, auth refresh)
# ABOUTME: Fully mocked with pytest-httpx — no test in this file touches the network

from __future__ import annotations

import json

import httpx
import pytest

import sgx.client as client_mod
from sgx.client import (
    DEFAULT_MODEL,
    XaiApiError,
    create_response,
    multi_agent_research,
    x_search,
)

CREDS = {
    "provider": "xai",
    "api_key": "xai-fake-key",
    "base_url": "https://api.x.ai/v1",
}

PURE_X_PAYLOAD = {
    "output_text": '{"results": [{"url": "https://x.com/a/status/1", "text": "hi", '
    '"author": "@a", "created_at": "2026-11-01T00:00:00Z"}]}',
    "usage": {"total_tokens": 42, "num_server_side_tools_used": 1},
}


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    """Retry backoff must not slow the suite down."""
    monkeypatch.setattr(client_mod.time, "sleep", lambda _seconds: None)


def test_x_search_raises_clear_error_on_missing_credentials():
    with pytest.raises(RuntimeError, match="No xAI credentials"):
        x_search("some query", credentials={"provider": "xai", "api_key": "", "base_url": ""})


def test_x_search_builds_payload_and_returns_usage(httpx_mock):
    httpx_mock.add_response(url="https://api.x.ai/v1/responses", method="POST", json=PURE_X_PAYLOAD)

    result = x_search("apple mlx", count=3, credentials=CREDS)

    assert result["model"] == DEFAULT_MODEL
    assert result["results"][0]["url"] == "https://x.com/a/status/1"
    assert result["usage"]["total_tokens"] == 42  # cost visibility for agents

    request = httpx_mock.get_request()
    body = json.loads(request.content)
    assert body["tools"][0]["type"] == "x_search"
    assert body["text"]["format"]["type"] == "json_schema"  # pure-X mode forces it
    assert request.headers["user-agent"].startswith("sgx/")


def test_x_search_passes_date_range_into_the_tool(httpx_mock):
    httpx_mock.add_response(url="https://api.x.ai/v1/responses", json=PURE_X_PAYLOAD)

    x_search("q", after="2026-11-01", before="2026-11-30", credentials=CREDS)

    tool = json.loads(httpx_mock.get_request().content)["tools"][0]
    assert tool["from_date"] == "2026-11-01"
    assert tool["to_date"] == "2026-11-30"


@pytest.mark.parametrize("bad", ["2026-9-1", "last week", "20261101", "2026-13-01"])
def test_x_search_rejects_malformed_dates_before_calling(httpx_mock, bad):
    with pytest.raises(ValueError, match="ISO date"):
        x_search("q", after=bad, credentials=CREDS)
    assert not httpx_mock.get_requests()  # no billed call was made


def test_x_search_parses_fenced_json_fallback(httpx_mock):
    httpx_mock.add_response(
        url="https://api.x.ai/v1/responses",
        json={"output_text": '```json\n{"results": [{"url": "https://x.com/b/status/2"}]}\n```'},
    )

    result = x_search("q", credentials=CREDS)

    assert result["results"][0]["url"] == "https://x.com/b/status/2"


def test_x_search_web_mode_keeps_synthesized_text(httpx_mock):
    httpx_mock.add_response(
        url="https://api.x.ai/v1/responses",
        json={"output_text": "A synthesized answer about the web.", "usage": {}},
    )

    result = x_search("q", web=True, credentials=CREDS)

    assert result["web"] is True
    assert result["results"] == []
    assert result["raw_text"].startswith("A synthesized answer")
    assert "text" not in json.loads(httpx_mock.get_request().content)  # no schema in web mode


def test_x_search_grok4_model_error_is_typed(httpx_mock):
    httpx_mock.add_response(
        url="https://api.x.ai/v1/responses",
        status_code=400,
        text='{"error": "only the grok-4 family is supported"}',
    )

    with pytest.raises(XaiApiError, match="Grok 4 family model") as excinfo:
        x_search("q", model="grok-3", credentials=CREDS)

    assert excinfo.value.status_code == 400


def test_non_success_is_typed_and_carries_status(httpx_mock):
    httpx_mock.add_response(
        url="https://api.x.ai/v1/responses", status_code=422, json={"error": "bad"}
    )

    with pytest.raises(XaiApiError) as excinfo:
        x_search("q", credentials=CREDS)

    assert excinfo.value.status_code == 422
    assert "xAI API error 422" in str(excinfo.value)


def test_transport_error_becomes_xai_api_error_after_retries(httpx_mock):
    httpx_mock.add_exception(httpx.ConnectError("boom"), is_reusable=True)

    with pytest.raises(XaiApiError, match="Could not reach the xAI API") as excinfo:
        x_search("q", credentials=CREDS)

    assert excinfo.value.retryable is True
    assert len(httpx_mock.get_requests()) == 3  # initial attempt + 2 retries


def test_rate_limit_is_retried_with_retry_after(httpx_mock):
    httpx_mock.add_response(
        url="https://api.x.ai/v1/responses",
        status_code=429,
        headers={"retry-after": "0"},
        json={"error": "slow down"},
    )
    httpx_mock.add_response(url="https://api.x.ai/v1/responses", json=PURE_X_PAYLOAD)

    result = x_search("q", credentials=CREDS)

    assert result["results"]
    assert len(httpx_mock.get_requests()) == 2


def test_server_error_on_post_is_not_retried(httpx_mock):
    """A 5xx may already have been billed; only 429 is safe to replay for POST."""
    httpx_mock.add_response(
        url="https://api.x.ai/v1/responses", status_code=503, json={"error": "unavailable"}
    )

    with pytest.raises(XaiApiError) as excinfo:
        x_search("q", credentials=CREDS)

    assert excinfo.value.status_code == 503
    assert len(httpx_mock.get_requests()) == 1


def _patch_auth_source(monkeypatch, source: str) -> None:
    """Make credential resolution hermetic (never read the host's ~/.sgx)."""
    monkeypatch.setattr(
        client_mod,
        "_resolve_auth",
        lambda credentials: ("xai-fake-key", "https://api.x.ai/v1", source),
    )


def test_401_refreshes_only_for_native_sgx_credentials(httpx_mock, monkeypatch):
    _patch_auth_source(monkeypatch, "sgx")
    refreshed: list[bool] = []

    def fake_refresh(_stale: str | None = None) -> bool:
        refreshed.append(True)
        return True

    monkeypatch.setattr(client_mod, "_refresh_sgx_token_now", fake_refresh)
    httpx_mock.add_response(
        url="https://api.x.ai/v1/responses", status_code=401, json={"error": "expired token"}
    )
    httpx_mock.add_response(url="https://api.x.ai/v1/responses", json=PURE_X_PAYLOAD)

    result = x_search("q")  # no explicit credentials -> store-resolved path

    assert result["results"]
    assert refreshed == [True]


def test_401_does_not_swap_an_env_key_for_an_sgx_token(httpx_mock, monkeypatch):
    _patch_auth_source(monkeypatch, "env")
    refreshed: list[bool] = []
    monkeypatch.setattr(
        client_mod, "_refresh_sgx_token_now", lambda _stale=None: refreshed.append(True) or True
    )
    httpx_mock.add_response(
        url="https://api.x.ai/v1/responses", status_code=401, json={"error": "invalid key"}
    )

    with pytest.raises(XaiApiError) as excinfo:
        x_search("q")

    assert excinfo.value.status_code == 401
    assert refreshed == []
    assert len(httpx_mock.get_requests()) == 1


def test_403_plan_tier_error_does_not_trigger_refresh(httpx_mock, monkeypatch):
    _patch_auth_source(monkeypatch, "sgx")
    refreshed: list[bool] = []
    monkeypatch.setattr(
        client_mod, "_refresh_sgx_token_now", lambda _stale=None: refreshed.append(True) or True
    )
    httpx_mock.add_response(
        url="https://api.x.ai/v1/responses",
        status_code=403,
        json={"error": "your plan does not include this model"},
    )

    with pytest.raises(XaiApiError) as excinfo:
        x_search("q")

    assert excinfo.value.status_code == 403
    assert refreshed == []


def test_multi_agent_research_validates_effort():
    with pytest.raises(ValueError, match="effort must be one of"):
        multi_agent_research("test query", effort="insane", credentials=CREDS)


def test_multi_agent_research_returns_usage_and_effort(httpx_mock):
    httpx_mock.add_response(
        url="https://api.x.ai/v1/responses",
        json={
            "output_text": "the answer",
            "usage": {"total_tokens": 1234, "cost_in_usd_ticks": 9},
        },
    )

    result = multi_agent_research("q", effort="low", tools=["web_search"], credentials=CREDS)

    assert result["output_text"] == "the answer"
    assert result["effort"] == "low"
    assert result["usage"]["total_tokens"] == 1234
    assert result["tools_used"] == ["web_search"]
    assert json.loads(httpx_mock.get_request().content)["reasoning"]["effort"] == "low"


def test_create_response_sends_previous_response_id(httpx_mock):
    httpx_mock.add_response(
        url="https://api.x.ai/v1/responses",
        json={"id": "resp_new", "output_text": "ok", "usage": {}},
    )

    result = create_response(
        input=[{"role": "user", "content": "Follow up question"}],
        model=DEFAULT_MODEL,
        previous_response_id="resp_fake_12345",
        credentials=CREDS,
    )

    assert result["id"] == "resp_new"
    body = json.loads(httpx_mock.get_request().content)
    assert body["previous_response_id"] == "resp_fake_12345"


def test_extract_output_text_real_api_shape():
    from sgx.client import extract_output_text

    payload = {
        "output": [
            {"type": "web_search_call", "status": "completed"},
            {
                "type": "message",
                "role": "assistant",
                "content": [
                    {"type": "output_text", "text": "hello "},
                    {"type": "output_text", "text": "world"},
                ],
            },
        ]
    }
    assert extract_output_text(payload) == "hello world"


def test_slim_search_result_drops_duplicate_raw_text():
    from sgx.client import slim_search_result

    pure = {"results": [{"url": "u"}], "raw_text": '{"results":[{"url":"u"}]}', "web": False}
    assert "raw_text" not in slim_search_result(pure)
    assert slim_search_result(pure, include_raw=True)["raw_text"].startswith("{")

    web = {"results": [], "raw_text": "synthesized answer", "web": True}
    assert slim_search_result(web)["raw_text"] == "synthesized answer"


def test_probe_connectivity(monkeypatch):
    class Resp:
        status_code = 200

    monkeypatch.setattr(client_mod, "_api_request", lambda *a, **k: Resp())
    probe = client_mod.probe_connectivity()
    assert probe["ok"] is True and probe["status_code"] == 200

    class Resp403:
        status_code = 403

    monkeypatch.setattr(client_mod, "_api_request", lambda *a, **k: Resp403())
    probe = client_mod.probe_connectivity()
    assert probe["ok"] is False and "rejected" in probe["detail"]


def test_user_agent_carries_package_version():
    from sgx import __version__
    from sgx.client import USER_AGENT

    assert USER_AGENT.startswith(f"sgx/{__version__}")


def test_read_timeout_on_post_is_not_retried(httpx_mock, monkeypatch):
    """A read timeout means the request may already be billed: never replay a POST."""
    _patch_auth_source(monkeypatch, "sgx")
    httpx_mock.add_exception(
        httpx.ReadTimeout("slow"), url="https://api.x.ai/v1/responses", is_reusable=True
    )

    with pytest.raises(XaiApiError, match="timed out"):
        x_search("q")

    assert len(httpx_mock.get_requests()) == 1


def test_read_timeout_on_get_is_retried(httpx_mock, monkeypatch):
    _patch_auth_source(monkeypatch, "sgx")
    httpx_mock.add_exception(
        httpx.ReadTimeout("slow"), url="https://api.x.ai/v1/models", is_reusable=True
    )

    probe = client_mod.probe_connectivity()

    assert probe["ok"] is False
    assert len(httpx_mock.get_requests()) == 3  # GET retries the full transient set


def test_401_on_final_attempt_still_uses_the_refreshed_token(httpx_mock, monkeypatch):
    """A refresh must not be swallowed by an exhausted retry budget."""
    _patch_auth_source(monkeypatch, "sgx")
    monkeypatch.setattr(client_mod, "_refresh_sgx_token_now", lambda _stale=None: True)
    httpx_mock.add_response(
        url="https://api.x.ai/v1/responses", status_code=401, json={"error": "expired token"}
    )
    httpx_mock.add_response(url="https://api.x.ai/v1/responses", json=PURE_X_PAYLOAD)

    resp = client_mod._api_request("POST", "/responses", json_body={}, max_retries=0)

    assert resp.status_code == 200
    assert len(httpx_mock.get_requests()) == 2


def test_retry_after_is_capped(httpx_mock, monkeypatch):
    _patch_auth_source(monkeypatch, "sgx")
    slept: list[float] = []
    monkeypatch.setattr(client_mod.time, "sleep", lambda seconds: slept.append(seconds))
    httpx_mock.add_response(
        url="https://api.x.ai/v1/responses",
        status_code=429,
        headers={"retry-after": "3600"},
        json={"error": "slow down"},
    )
    httpx_mock.add_response(url="https://api.x.ai/v1/responses", json=PURE_X_PAYLOAD)

    x_search("q")

    assert slept and slept[0] <= client_mod._RETRY_AFTER_CAP_SECONDS


def test_retry_after_zero_does_not_fall_back_to_backoff(httpx_mock, monkeypatch):
    _patch_auth_source(monkeypatch, "sgx")
    slept: list[float] = []
    monkeypatch.setattr(client_mod.time, "sleep", lambda seconds: slept.append(seconds))
    httpx_mock.add_response(
        url="https://api.x.ai/v1/responses",
        status_code=429,
        headers={"retry-after": "0"},
        json={"error": "slow down"},
    )
    httpx_mock.add_response(url="https://api.x.ai/v1/responses", json=PURE_X_PAYLOAD)

    x_search("q")

    assert slept == [0.0]


def test_refresh_does_not_consume_the_retry_budget(httpx_mock, monkeypatch):
    """401 -> 429 -> 429 with max_retries=2 must still use both retries."""
    _patch_auth_source(monkeypatch, "sgx")
    monkeypatch.setattr(client_mod, "_refresh_sgx_token_now", lambda _stale=None: True)
    httpx_mock.add_response(
        url="https://api.x.ai/v1/responses", status_code=401, json={"error": "expired token"}
    )
    for _ in range(3):  # two retryable 429s plus the final one that gives up
        httpx_mock.add_response(
            url="https://api.x.ai/v1/responses",
            status_code=429,
            headers={"retry-after": "0"},
            json={"error": "slow down"},
        )

    resp = client_mod._api_request("POST", "/responses", json_body={}, max_retries=2)

    assert resp.status_code == 429
    # 401 pass is free, then two retries, then the final attempt: 4 requests.
    assert len(httpx_mock.get_requests()) == 4


def test_retry_after_nan_falls_back_to_backoff(httpx_mock, monkeypatch):
    _patch_auth_source(monkeypatch, "sgx")
    slept: list[float] = []
    monkeypatch.setattr(client_mod.time, "sleep", lambda seconds: slept.append(seconds))
    httpx_mock.add_response(
        url="https://api.x.ai/v1/responses",
        status_code=429,
        headers={"retry-after": "nan"},
        json={"error": "slow down"},
    )
    httpx_mock.add_response(url="https://api.x.ai/v1/responses", json=PURE_X_PAYLOAD)

    x_search("q")

    assert slept and slept[0] > 0  # backoff used, not a NaN sleep
