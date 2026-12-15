"""The triage pipeline: parse -> thread -> pre-scan -> model -> validate -> guard."""

from __future__ import annotations

import os
from collections import Counter
from datetime import UTC, datetime

from pydantic import ValidationError

from .llm import ModelClient, ModelRequest, ProviderError, effort_from_env, model_from_env
from .models import (
    TRIAGE_JSON_SCHEMA,
    Category,
    Draft,
    Email,
    InboxReport,
    Thread,
    ThreadTriage,
    Tone,
    TriageOutput,
)
from .prompts import SYSTEM_PROMPT, build_user_prompt, owner_display_name
from .safety import SafetyScan, apply_guards, same_site, scan_thread
from .threads import group_threads


def infer_owner(emails: list[Email], explicit: str | None = None) -> str:
    """The inbox owner: explicit value, ``INBOX_OWNER``, else the most common recipient."""
    if explicit:
        return explicit.lower()
    if env := os.environ.get("INBOX_OWNER"):
        return env.lower()
    counts = Counter(addr for e in emails for addr in e.to)
    if not counts:
        return "me@example.com"
    return counts.most_common(1)[0][0]


def _error_output(reason: str) -> TriageOutput:
    return TriageOutput(
        category=Category.ACTION_REQUIRED,
        priority=3,
        summary=f"Could not triage automatically ({reason}) — review this thread manually.",
        tasks=[],
        reply_needed=False,
        reply_draft=None,
        suspicious_signals=[],
    )


def call_model(client: ModelClient, request: ModelRequest) -> tuple[TriageOutput, str]:
    """Call the model, check ``stop_reason`` first, validate JSON; retry once if invalid.

    Returns ``(output, source)`` where source is the client's source or ``"error"``.
    """
    last_problem = ""
    for attempt in range(2):
        req = request
        if attempt and last_problem:
            req = ModelRequest(
                model=request.model,
                system=request.system,
                user=request.user
                + f"\n\nYour previous answer was rejected ({last_problem}). Return valid JSON.",
                output_schema=request.output_schema,
                effort=request.effort,
                max_tokens=request.max_tokens,
                metadata=request.metadata,
            )
        try:
            response = client.complete(req)
        except ProviderError as exc:
            if exc.kind == "auth":
                raise
            return _error_output(f"API error: {exc.kind}"), "error"
        if response.stop_reason == "refusal":
            return _error_output("model declined"), "error"
        if response.stop_reason == "max_tokens":
            last_problem = "output was truncated"
            continue
        try:
            return TriageOutput.model_validate_json(response.text), response.source
        except ValidationError as exc:
            last_problem = f"schema validation failed: {exc.error_count()} error(s)"
    return _error_output(last_problem or "invalid output"), "error"


def _reply_address(inbound: Email) -> str:
    """Code, not the model, picks the recipient: the sender (or a same-domain Reply-To)."""
    if inbound.reply_to and same_site(
        inbound.reply_to.rsplit("@", 1)[-1], inbound.from_addr.rsplit("@", 1)[-1]
    ):
        return inbound.reply_to
    return inbound.from_addr


def _reply_subject(subject: str) -> str:
    return subject if subject.lower().startswith("re:") else f"Re: {subject}"


def triage_thread(
    thread: Thread,
    all_threads: list[Thread],
    client: ModelClient,
    owner: str,
    tone: Tone,
    model: str | None = None,
    effort: str | None = None,
) -> ThreadTriage:
    scan: SafetyScan = scan_thread(thread, owner)
    system = SYSTEM_PROMPT.replace("{owner_name}", owner_display_name(owner))
    request = ModelRequest(
        model=model or model_from_env(),
        system=system,
        user=build_user_prompt(thread, owner, tone, scan),
        output_schema=TRIAGE_JSON_SCHEMA,
        effort=effort or effort_from_env(),
        metadata={"thread": thread, "owner": owner, "tone": tone, "scan": scan},
    )
    raw, source = call_model(client, request)
    guarded, actions = apply_guards(raw, thread, scan, all_threads, owner)

    inbound = thread.latest_inbound(owner)
    draft: Draft | None = None
    if guarded.reply_draft:
        latest = thread.latest
        draft = Draft(
            to=_reply_address(inbound),
            subject=_reply_subject(latest.subject or thread.subject),
            in_reply_to=latest.message_id,
            references=[*latest.references, latest.message_id][-20:],
            tone=tone,
            body=guarded.reply_draft,
        )
    return ThreadTriage(
        thread_id=thread.thread_id,
        subject=thread.subject,
        sender=inbound.sender,
        sender_email=inbound.from_addr,
        date=thread.latest.date,
        message_count=len(thread.messages),
        message_ids=[m.message_id for m in thread.messages],
        attachments=thread.attachments,
        category=guarded.category,
        priority=guarded.priority,
        summary=guarded.summary,
        tasks=guarded.tasks,
        reply_needed=guarded.reply_needed,
        draft=draft,
        safety_signals=scan.signals,
        model_signals=guarded.suspicious_signals,
        guard_actions=actions,
        source="error" if source == "error" else ("mock" if source == "mock" else "claude"),
    )


def triage_inbox(
    emails: list[Email],
    client: ModelClient,
    owner: str | None = None,
    tone: Tone = Tone.FRIENDLY,
) -> InboxReport:
    owner_addr = infer_owner(emails, owner)
    threads = group_threads(emails, owner_addr)
    results = [triage_thread(t, threads, client, owner_addr, tone) for t in threads]
    return InboxReport(
        mode="mock" if client.source == "mock" else "claude",
        owner=owner_addr,
        generated_at=datetime.now(UTC),
        tone=tone,
        threads=results,
    )
