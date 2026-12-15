"""Model client abstraction: the real Claude client and the deterministic mock.

Both implement :class:`ModelClient`. The triage pipeline builds the same
:class:`ModelRequest` for either one and validates the returned JSON with pydantic, so the
mock exercises the real parsing and guard code paths. The only network call anywhere in
this package is ``AnthropicClient.complete`` (the Claude Messages API).
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

FALLBACK_BETA = "server-side-fallback-2026-07-01"
DEFAULT_MODEL = "claude-opus-5-5"
DEFAULT_EFFORT = "medium"
AUTH_HINT = (
    "no usable Claude credentials. Run `ant auth login` (or export ANTHROPIC_API_KEY in your "
    "own shell), or rerun with --mock to use the offline heuristics."
)


class ProviderError(RuntimeError):
    """A call that did not produce a usable response. ``kind == "auth"`` is fatal."""

    def __init__(self, kind: str, message: str, status_code: int | None = None) -> None:
        super().__init__(f"{kind}: {message}")
        self.kind = kind
        self.status_code = status_code


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0


@dataclass
class ModelRequest:
    """Provider-neutral request. ``system`` is stable and cached; ``user`` holds the email."""

    model: str
    system: str
    user: str
    output_schema: dict[str, Any]
    effort: str = DEFAULT_EFFORT
    max_tokens: int = 4000
    #: Structured context for non-network clients (the mock reads the parsed thread here
    #: instead of re-parsing the prompt). Never sent to the API.
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class ModelResponse:
    text: str
    stop_reason: str
    served_model: str
    usage: Usage
    latency_s: float
    refusal_category: str | None = None
    fallback_used: bool = False
    source: str = "claude"  # "claude" | "mock"


class ModelClient(Protocol):
    label: str
    source: str

    def complete(self, request: ModelRequest) -> ModelResponse: ...


def model_from_env() -> str:
    return os.environ.get("CLAUDE_MODEL") or DEFAULT_MODEL


def effort_from_env() -> str:
    return os.environ.get("CLAUDE_EFFORT") or DEFAULT_EFFORT


class AnthropicClient:
    """Real Claude via the official ``anthropic`` SDK (``claude-opus-5-5``).

    * ``client.beta.messages.create`` with ``betas=[FALLBACK_BETA]`` and
      ``fallbacks="default"``.
    * ``output_config={"format": {"type": "json_schema", ...}, "effort": ...}``: structured
      output plus explicit effort. No ``thinking``/``temperature``/prefill: thinking is
      always on for this model and those parameters are rejected.
    * the stable system prompt carries ``cache_control``; the email goes in the user turn.
    """

    label = "Claude API"
    source = "claude"

    def __init__(self, sdk_client: Any | None = None, enable_fallbacks: bool = True) -> None:
        if sdk_client is None:
            import anthropic

            # Credentials: ANTHROPIC_API_KEY or an `ant auth login` profile.
            sdk_client = anthropic.Anthropic(max_retries=3, timeout=120.0)
        self._client = sdk_client
        self.enable_fallbacks = enable_fallbacks

    def build_kwargs(self, request: ModelRequest) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "model": request.model,
            "max_tokens": request.max_tokens,
            "system": [
                {"type": "text", "text": request.system, "cache_control": {"type": "ephemeral"}}
            ],
            "messages": [{"role": "user", "content": request.user}],
            "output_config": {
                "format": {"type": "json_schema", "schema": request.output_schema},
                "effort": request.effort,
            },
        }
        if self.enable_fallbacks:
            kwargs["betas"] = [FALLBACK_BETA]
            kwargs["fallbacks"] = "default"
        return kwargs

    def complete(self, request: ModelRequest) -> ModelResponse:
        import anthropic

        kwargs = self.build_kwargs(request)
        started = time.perf_counter()
        try:
            message = self._client.beta.messages.create(**kwargs)
        except anthropic.RateLimitError as exc:
            raise ProviderError("rate_limited", str(exc), exc.status_code) from exc
        except anthropic.AuthenticationError as exc:
            raise ProviderError("auth", AUTH_HINT, exc.status_code) from exc
        except anthropic.APIStatusError as exc:
            raise ProviderError("api_status", str(exc), exc.status_code) from exc
        except anthropic.APIConnectionError as exc:
            raise ProviderError("connection", str(exc)) from exc
        except TypeError as exc:
            # The SDK raises TypeError when no credentials can be resolved at all.
            if "authentication method" in str(exc):
                raise ProviderError("auth", AUTH_HINT) from exc
            raise
        return self.parse_message(message, time.perf_counter() - started)

    @staticmethod
    def parse_message(message: Any, latency_s: float) -> ModelResponse:
        stop_reason = str(message.stop_reason or "unknown")
        refusal_category: str | None = None
        if stop_reason == "refusal":
            details = getattr(message, "stop_details", None)
            refusal_category = getattr(details, "category", None) if details else None
        # Text is read only after the stop reason is known; callers check it before parsing.
        text = "".join(
            block.text for block in message.content if getattr(block, "type", None) == "text"
        )
        usage = message.usage
        iterations = getattr(usage, "iterations", None) or []
        return ModelResponse(
            text=text,
            stop_reason=stop_reason,
            served_model=str(message.model),
            usage=Usage(
                input_tokens=int(usage.input_tokens or 0),
                output_tokens=int(usage.output_tokens or 0),
                cache_read_input_tokens=int(getattr(usage, "cache_read_input_tokens", 0) or 0),
                cache_creation_input_tokens=int(
                    getattr(usage, "cache_creation_input_tokens", 0) or 0
                ),
            ),
            latency_s=latency_s,
            refusal_category=refusal_category,
            fallback_used=any(getattr(i, "type", None) == "fallback_message" for i in iterations),
            source="claude",
        )


def mock_requested(flag: bool = False) -> bool:
    return flag or os.environ.get("AGENT_MOCK", "").strip().lower() in {"1", "true", "yes"}


def make_client(mock: bool) -> ModelClient:
    if mock:
        from .mock import MockClient

        return MockClient()
    return AnthropicClient()
