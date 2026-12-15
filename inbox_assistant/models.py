"""Data models: parsed email, threads, and the validated triage contract.

``TriageOutput`` is the JSON contract the model (Claude or the mock) must return for one
thread. Everything the model says is validated by pydantic before the rest of the program
sees it, and then passed through the safety guards in :mod:`inbox_assistant.safety`.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class Category(StrEnum):
    URGENT = "urgent"
    NEEDS_REPLY = "needs_reply"
    ACTION_REQUIRED = "action_required"
    FYI = "fyi"
    NEWSLETTER = "newsletter"
    SUSPICIOUS = "suspicious"

    @property
    def label(self) -> str:
        return CATEGORY_LABELS[self]


CATEGORY_LABELS: dict[Category, str] = {
    Category.URGENT: "Urgent",
    Category.NEEDS_REPLY: "Needs reply",
    Category.ACTION_REQUIRED: "Action required",
    Category.FYI: "FYI",
    Category.NEWSLETTER: "Newsletter",
    Category.SUSPICIOUS: "Suspicious",
}


class Tone(StrEnum):
    FORMAL = "formal"
    FRIENDLY = "friendly"
    BRIEF = "brief"


Source = Literal["mock", "claude", "error"]


# --------------------------------------------------------------------------- parsed email


class Link(BaseModel):
    text: str
    href: str


class Email(BaseModel):
    """One parsed message. Bodies are plain text; attachments are names only (never opened)."""

    model_config = ConfigDict(frozen=False)

    message_id: str
    in_reply_to: str | None = None
    references: list[str] = Field(default_factory=list)
    from_name: str = ""
    from_addr: str = ""
    reply_to: str | None = None
    to: list[str] = Field(default_factory=list)
    cc: list[str] = Field(default_factory=list)
    subject: str = ""
    date: datetime | None = None
    text: str = ""
    was_html_only: bool = False
    hidden_text: str = ""  # text hidden by CSS/attributes in the HTML part (never shown)
    links: list[Link] = Field(default_factory=list)
    attachments: list[str] = Field(default_factory=list)
    list_unsubscribe: str | None = None
    source: str = ""  # file name / mbox index / json index it came from

    @property
    def sender(self) -> str:
        return self.from_name or self.from_addr


class Thread(BaseModel):
    thread_id: str
    subject: str
    messages: list[Email]

    @property
    def latest(self) -> Email:
        return self.messages[-1]

    def latest_inbound(self, owner: str) -> Email:
        """Most recent message not sent by the inbox owner (falls back to the latest)."""
        owner_l = owner.lower()
        for msg in reversed(self.messages):
            if msg.from_addr.lower() != owner_l:
                return msg
        return self.messages[-1]

    @property
    def attachments(self) -> list[str]:
        return [name for m in self.messages for name in m.attachments]

    def message_ids(self) -> set[str]:
        return {m.message_id for m in self.messages}


# --------------------------------------------------------------------------- model contract


class Task(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=300)
    due: str | None = Field(default=None, max_length=60)
    owner: str | None = Field(default=None, max_length=120)


class TriageOutput(BaseModel):
    """What the model must return for one thread (validated; extra keys rejected)."""

    model_config = ConfigDict(extra="forbid")

    category: Category
    priority: int = Field(ge=1, le=5)
    summary: str = Field(min_length=1, max_length=240)
    tasks: list[Task] = Field(default_factory=list, max_length=10)
    reply_needed: bool
    reply_draft: str | None = Field(default=None, max_length=4000)
    suspicious_signals: list[str] = Field(default_factory=list, max_length=10)

    @field_validator("summary")
    @classmethod
    def _one_line(cls, value: str) -> str:
        return " ".join(value.split())


def _nullable(schema: dict[str, Any]) -> dict[str, Any]:
    return {"anyOf": [schema, {"type": "null"}]}


#: JSON schema sent to the API as a structured-output format. Kept hand-written (and
#: tested against ``TriageOutput``) so it stays within structured-output limits.
TRIAGE_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "category": {"type": "string", "enum": [c.value for c in Category]},
        "priority": {"type": "integer", "enum": [1, 2, 3, 4, 5]},
        "summary": {"type": "string"},
        "tasks": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "due": _nullable({"type": "string"}),
                    "owner": _nullable({"type": "string"}),
                },
                "required": ["text", "due", "owner"],
                "additionalProperties": False,
            },
        },
        "reply_needed": {"type": "boolean"},
        "reply_draft": _nullable({"type": "string"}),
        "suspicious_signals": {"type": "array", "items": {"type": "string"}},
    },
    "required": [
        "category",
        "priority",
        "summary",
        "tasks",
        "reply_needed",
        "reply_draft",
        "suspicious_signals",
    ],
    "additionalProperties": False,
}


# --------------------------------------------------------------------------- results


class SafetySignal(BaseModel):
    kind: Literal["injection", "hidden_text", "phishing"]
    detail: str


class Draft(BaseModel):
    to: str
    subject: str
    in_reply_to: str
    references: list[str]
    tone: Tone
    body: str


class ThreadTriage(BaseModel):
    """Final, guarded result for one thread: what the CLI, digest and web UI show."""

    thread_id: str
    subject: str
    sender: str
    sender_email: str
    date: datetime | None
    message_count: int
    message_ids: list[str]
    attachments: list[str]
    category: Category
    priority: int
    summary: str
    tasks: list[Task]
    reply_needed: bool
    draft: Draft | None
    safety_signals: list[SafetySignal]
    model_signals: list[str]
    guard_actions: list[str]
    source: Source


class InboxReport(BaseModel):
    mode: Literal["mock", "claude"]
    owner: str
    generated_at: datetime
    tone: Tone
    threads: list[ThreadTriage]

    def ordered(self) -> list[ThreadTriage]:
        """Highest priority first; newest first within a priority."""
        return sorted(
            self.threads,
            key=lambda t: (-t.priority, -(t.date.timestamp() if t.date else 0.0), t.thread_id),
        )
