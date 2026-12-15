"""The real Claude code path, verified with real SDK types and no network or API key."""

from __future__ import annotations

from typing import Any

import anthropic
import httpx2
import pytest
from anthropic.types.beta import BetaMessage

from inbox_assistant.llm import (
    AUTH_HINT,
    DEFAULT_MODEL,
    FALLBACK_BETA,
    AnthropicClient,
    ModelRequest,
    ProviderError,
)
from inbox_assistant.models import TRIAGE_JSON_SCHEMA


def _message(stop_reason: str = "end_turn", text: str = '{"ok": true}', **extra: Any):
    data: dict[str, Any] = {
        "id": "msg_test",
        "type": "message",
        "role": "assistant",
        "model": "claude-opus-5-5",
        "content": [{"type": "text", "text": text}],
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {"input_tokens": 100, "output_tokens": 20, "cache_read_input_tokens": 50},
    }
    data.update(extra)
    return BetaMessage.model_validate(data)


class FakeMessages:
    def __init__(self, result: Any) -> None:
        self.result = result
        self.kwargs: dict[str, Any] = {}

    def create(self, **kwargs: Any) -> Any:
        self.kwargs = kwargs
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


class FakeSDK:
    def __init__(self, result: Any) -> None:
        self.beta = type("Beta", (), {})()
        self.beta.messages = FakeMessages(result)


def _request() -> ModelRequest:
    return ModelRequest(
        model=DEFAULT_MODEL,
        system="SYSTEM",
        user="<untrusted_email>x</untrusted_email>",
        output_schema=TRIAGE_JSON_SCHEMA,
        metadata={"thread": object()},
    )


def test_request_shape_matches_current_api():
    sdk = FakeSDK(_message())
    AnthropicClient(sdk_client=sdk).complete(_request())
    kw = sdk.beta.messages.kwargs
    assert kw["model"] == "claude-opus-5-5"
    assert kw["betas"] == [FALLBACK_BETA] == ["server-side-fallback-2026-07-01"]
    assert kw["fallbacks"] == "default"
    assert kw["output_config"] == {
        "format": {"type": "json_schema", "schema": TRIAGE_JSON_SCHEMA},
        "effort": "medium",
    }
    assert kw["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert kw["messages"] == [{"role": "user", "content": "<untrusted_email>x</untrusted_email>"}]
    for forbidden in ("thinking", "temperature", "top_p", "top_k", "tool_choice", "metadata"):
        assert forbidden not in kw


def test_parse_success_and_usage():
    resp = AnthropicClient(sdk_client=FakeSDK(_message())).complete(_request())
    assert resp.text == '{"ok": true}'
    assert resp.stop_reason == "end_turn"
    assert resp.source == "claude"
    assert resp.usage.input_tokens == 100 and resp.usage.cache_read_input_tokens == 50


def test_refusal_stop_reason_is_reported():
    msg = _message(stop_reason="refusal", text="")
    resp = AnthropicClient(sdk_client=FakeSDK(msg)).complete(_request())
    assert resp.stop_reason == "refusal"


def _status_error(cls: type[anthropic.APIStatusError], code: int) -> anthropic.APIStatusError:
    req = httpx2.Request("POST", "https://api.anthropic.invalid/v1/messages")
    return cls("err", response=httpx2.Response(code, request=req), body=None)


@pytest.mark.parametrize(
    ("exc", "kind"),
    [
        (_status_error(anthropic.AuthenticationError, 401), "auth"),
        (_status_error(anthropic.RateLimitError, 429), "rate_limited"),
        (_status_error(anthropic.InternalServerError, 500), "api_status"),
        (TypeError("Could not resolve authentication method"), "auth"),
    ],
)
def test_errors_map_to_provider_errors(exc, kind):
    with pytest.raises(ProviderError) as info:
        AnthropicClient(sdk_client=FakeSDK(exc)).complete(_request())
    assert info.value.kind == kind
    if kind == "auth":
        assert "ant auth login" in str(info.value) and "--mock" in AUTH_HINT
