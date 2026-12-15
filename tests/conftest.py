from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from inbox_assistant.llm import ModelRequest, ModelResponse, Usage
from inbox_assistant.mock import MockClient
from inbox_assistant.models import Email, InboxReport
from inbox_assistant.parsing import load_inbox
from inbox_assistant.triage import triage_inbox

ROOT = Path(__file__).resolve().parent.parent
SAMPLES = ROOT / "samples" / "inbox"
OWNER = "priya@brightleaf.example.com"


@pytest.fixture(scope="session")
def sample_emails() -> list[Email]:
    return load_inbox(SAMPLES)[0]


@pytest.fixture(scope="session")
def mock_report(sample_emails: list[Email]) -> InboxReport:
    return triage_inbox(sample_emails, MockClient(), owner=OWNER)


def by_message_id(report: InboxReport, message_id: str):
    return next(t for t in report.threads if message_id in t.message_ids)


class ScriptedClient:
    """A fake 'model' returning scripted outputs: simulates a naive or compromised model."""

    label = "scripted test double"
    source = "claude"

    def __init__(
        self,
        responses: list[dict[str, Any] | str | tuple[str, str]]
        | Callable[[ModelRequest], dict[str, Any]],
    ) -> None:
        self.responses = responses
        self.requests: list[ModelRequest] = []

    def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        if callable(self.responses):
            item: Any = self.responses(request)
        else:
            item = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        stop = "end_turn"
        if isinstance(item, tuple):
            stop, item = item
        text = item if isinstance(item, str) else json.dumps(item)
        return ModelResponse(
            text=text, stop_reason=stop, served_model="test", usage=Usage(), latency_s=0.0
        )


def triage_json(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "category": "needs_reply",
        "priority": 3,
        "summary": "Customer asks a question.",
        "tasks": [],
        "reply_needed": False,
        "reply_draft": None,
        "suspicious_signals": [],
    }
    base.update(overrides)
    return base
