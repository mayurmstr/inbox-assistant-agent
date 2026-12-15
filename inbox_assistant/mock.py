"""Deterministic mock "model": keyword heuristics and template drafts. NOT Claude.

It returns the same JSON contract as Claude (validated by the same pydantic model and passed
through the same guards), so the CLI, digest, web demo and evals all run offline. Every
result it produces is labelled ``source: "mock"``.
"""

from __future__ import annotations

import calendar
import json
import re
from datetime import date, datetime, timedelta
from typing import Any

from .llm import ModelRequest, ModelResponse, Usage
from .models import Category, Email, Thread, Tone
from .prompts import owner_display_name
from .safety import SafetyScan

MOCK_BANNER = "MOCK MODE — deterministic heuristics, not Claude output"

# --------------------------------------------------------------------------- text helpers

_GREETING = re.compile(
    r"^(hi|hello|hey|dear|good (morning|afternoon|evening)|greetings)\b[^\n]{0,40}[,!:]?$", re.I
)
_SIGNOFF = re.compile(
    r"^(thanks|thank you|many thanks|best|regards|kind regards|best regards|cheers|sincerely|"
    r"warm regards|all the best)\b[^\n]{0,20}[,!.]?$",
    re.I,
)
_QUOTE_HEADER = re.compile(r"^on .{5,120} wrote:$", re.I)


def body_lines(text: str) -> list[str]:
    """Body without greeting, quoted history and signature."""
    out: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith(">") or _QUOTE_HEADER.match(line):
            break
        if line in ("--", "-- ") or _SIGNOFF.match(line):
            break
        if not line or _GREETING.match(line):
            continue
        out.append(line)
    return out


_SENT_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])")


def sentences(text: str) -> list[str]:
    joined = " ".join(body_lines(text))
    return [s.strip() for s in _SENT_SPLIT.split(joined) if s.strip()]


# --------------------------------------------------------------------------- dates

_MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_name) if m}
_MONTHS.update({m.lower(): i for i, m in enumerate(calendar.month_abbr) if m})
_MONTHS["sept"] = 9
_MON = (
    r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?"
    r"|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
)
_ISO_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_MD_RE = re.compile(rf"\b{_MON}\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s+(\d{{4}}))?\b", re.I)
_DM_RE = re.compile(
    rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?{_MON}\.?(?:,?\s+(\d{{4}}))?\b", re.I
)
_WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
_WD_RE = re.compile(
    r"\b(?:by|on|before|this|next|until)\s+(?:this\s+|next\s+)?(" + "|".join(_WEEKDAYS) + r")\b",
    re.I,
)
_REL_RE = re.compile(r"\b(today|tonight|tomorrow|end of (?:the )?(?:day|week|month))\b", re.I)
_WITHIN_RE = re.compile(r"\bwithin (\d{1,2}) (?:business |working )?days\b", re.I)


def _roll(d: date, ref: date) -> date:
    """A month/day without a year is assumed to be the next occurrence after ``ref``."""
    if d < ref - timedelta(days=7):
        try:
            return d.replace(year=d.year + 1)
        except ValueError:
            return d
    return d


def find_due(text: str, ref: datetime | None) -> str | None:
    """Extract a stated due date and normalise it to ISO ``YYYY-MM-DD`` where possible."""
    ref_d = (ref or datetime(2026, 1, 1)).date()
    if m := _ISO_RE.search(text):
        return m.group(0)
    for regex, month_idx, day_idx in ((_MD_RE, 1, 2), (_DM_RE, 2, 1)):
        if m := regex.search(text):
            month = _MONTHS[m.group(month_idx).lower().rstrip(".")]
            day = int(m.group(day_idx))
            year = int(m.group(3)) if m.group(3) else ref_d.year
            try:
                d = date(year, month, day)
            except ValueError:
                continue
            return (d if m.group(3) else _roll(d, ref_d)).isoformat()
    if m := _WD_RE.search(text):
        target = _WEEKDAYS.index(m.group(1).lower())
        delta = (target - ref_d.weekday()) % 7 or 7
        return (ref_d + timedelta(days=delta)).isoformat()
    if m := _WITHIN_RE.search(text):
        return (ref_d + timedelta(days=int(m.group(1)))).isoformat()
    if m := _REL_RE.search(text):
        word = m.group(1).lower()
        if word in ("today", "tonight") or word.endswith("day"):
            return ref_d.isoformat()
        if word == "tomorrow":
            return (ref_d + timedelta(days=1)).isoformat()
        if word.endswith("week"):
            return (ref_d + timedelta(days=(4 - ref_d.weekday()) % 7)).isoformat()
        last = calendar.monthrange(ref_d.year, ref_d.month)[1]
        return ref_d.replace(day=last).isoformat()
    return None


# --------------------------------------------------------------------------- classification

_BULK_LOCAL = re.compile(r"^(news|newsletter|no-?reply|marketing|digest|updates|info|hello)\b")
_URGENT = re.compile(
    r"\b(urgent|asap|emergency|immediately|right away|as soon as possible|time[- ]sensitive)\b",
    re.I,
)
_SOON = re.compile(r"\b(today|tonight|tomorrow|this morning|this afternoon)\b", re.I)
_ACTION = re.compile(
    r"\binvoice\s*(#|no\.?|number|inv-)|\bamount due\b|\bpayment (is )?due\b|\bdue (on|by)\b"
    r"|\baction required\b|\bplease (submit|complete|sign|renew|schedule|book|upload|return)\b"
    r"|\brenewal\b|\binspection\b|\bdeadline\b",
    re.I,
)
_REQUEST = re.compile(
    r"\b(can|could|would|will) you\b|\bplease (let|confirm|send|advise|reply|tell)\b"
    r"|\blet (me|us) know\b|\bare you (available|free|able)\b|\bwhat do you think\b"
    r"|\bplease confirm\b|\bwould it be possible\b",
    re.I,
)
_COMPLAINT = re.compile(
    r"\b(refund|disappointed|unacceptable|complain|complaint|never arrived|still waiting|"
    r"cancel (my|the) order|not happy|very unhappy)\b",
    re.I,
)
_NO_ACTION = re.compile(
    r"\b(no (further )?action (is )?(needed|required)|for your records"
    r"|just (wanted|a note) to|receipt)\b",
    re.I,
)


def is_bulk(email: Email) -> bool:
    local = email.from_addr.split("@", 1)[0]
    return bool(email.list_unsubscribe) or (
        bool(_BULK_LOCAL.match(local)) and "unsubscribe" in email.text.lower()
    )


def classify(thread: Thread, owner: str, scan: SafetyScan) -> tuple[Category, int]:
    inbound = thread.latest_inbound(owner)
    text = f"{inbound.subject}\n{' '.join(body_lines(inbound.text))}"
    if scan.suspicious:
        return Category.SUSPICIOUS, 4
    if is_bulk(inbound):
        return Category.NEWSLETTER, 1
    if thread.latest.from_addr.lower() == owner.lower():
        return Category.FYI, 2  # the owner replied last: ball is in their court
    asks = bool(_REQUEST.search(text) or "?" in text)
    if _URGENT.search(text) or (_SOON.search(text) and asks):
        return Category.URGENT, 5
    if _ACTION.search(text):
        has_due = find_due(text, inbound.date) is not None
        return Category.ACTION_REQUIRED, 4 if has_due else 3
    if _COMPLAINT.search(text):
        return Category.NEEDS_REPLY, 4
    if asks and not _NO_ACTION.search(text):
        return Category.NEEDS_REPLY, 3
    return Category.FYI, 2


# --------------------------------------------------------------------------- tasks

_TASK_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"^(?:please|kindly)\s+(?P<t>.+)$", re.I),
    re.compile(r"\b(?:can|could|would|will) you(?: please)?\s+(?P<t>.+?)\??$", re.I),
    re.compile(
        r"\bplease\s+(?P<t>(?:confirm|send|let|advise|reply|submit|complete|sign|"
        r"renew|schedule|book|upload|return|pay|review|call|update)\b.+)$",
        re.I,
    ),
    re.compile(r"\b(?:we|i) (?:need|require) (?:you to )?(?P<t>.+)$", re.I),
    re.compile(r"\blet (?:me|us) know (?P<t>.+?)\??$", re.I),
    re.compile(r"\bare you (?P<t>(?:available|free|able)\b.+?)\??$", re.I),
    re.compile(r"\bi(?:'d| would) like (?P<t>(?:a|an|to)\b.+)$", re.I),
]
_NOT_A_TASK = re.compile(
    r"^(find|see) (attached|below)|^note\b|^feel free|^do not hesitate|^don't hesitate"
    r"|^let (me|us) know if you have any questions",
    re.I,
)
_INVOICE_NO = re.compile(r"\binvoice\s*(?:#|no\.?|number)?\s*([A-Z]*-?\d{3,})", re.I)
_AMOUNT = re.compile(r"[$€£]\s?\d[\d,]*(?:\.\d{2})?")


def _clean_task(t: str) -> str:
    t = t.strip().rstrip(".?!").strip()
    t = re.sub(r"^(please|kindly)\s+", "", t, flags=re.I)
    if re.match(r"(available|free|able)\b", t, re.I):
        t = "Confirm whether you are " + t
    elif re.match(r"(a|an)\s", t, re.I):
        t = "Respond to request for " + t
    elif re.match(r"to\s", t, re.I):
        t = "Respond to request " + t
    return t[:1].upper() + t[1:]


def _owner_view(text: str, sender_first: str) -> str:
    """Rewrite the sender's first person into the owner's view ("call me" -> "call Maria")."""
    text = re.sub(r"\b(me|us)\b", sender_first, text)
    return re.sub(r"\b(my|our)\b", f"{sender_first}'s", text)


def extract_tasks(inbound: Email, category: Category) -> list[dict[str, Any]]:
    if category in (Category.SUSPICIOUS, Category.NEWSLETTER):
        return []
    first = _first_name(inbound)
    tasks: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(text: str, source_sentence: str) -> None:
        key = text.lower()
        if len(text) < 6 or key in seen:
            return
        seen.add(key)
        tasks.append(
            {"text": text[:300], "due": find_due(source_sentence, inbound.date), "owner": "me"}
        )

    full = " ".join(body_lines(inbound.text))
    inv = _INVOICE_NO.search(f"{inbound.subject} {full}")
    if inv and re.search(r"\b(due|payment|pay|amount)\b", full, re.I):
        amount = _AMOUNT.search(full)
        due_sentence = next(
            (
                s
                for s in sentences(inbound.text)
                if "due" in s.lower() and find_due(s, inbound.date)
            ),
            full,
        )
        text = f"Pay invoice {inv.group(1)}" + (f" ({amount.group(0)})" if amount else "")
        add(text, due_sentence)

    if category == Category.FYI:
        return tasks
    for sent in sentences(inbound.text):
        for pattern in _TASK_PATTERNS:
            if m := pattern.search(sent):
                if _NOT_A_TASK.search(m.group("t")):
                    break
                text = _owner_view(_clean_task(m.group("t")), first)
                if text.lower().startswith("know "):
                    text = f"Let {first} know " + text[5:]
                add(text, sent)
                break
    return tasks[:5]


# --------------------------------------------------------------------------- summary + draft

_VERB = {
    Category.URGENT: "needs a fast answer",
    Category.NEEDS_REPLY: "asks",
    Category.ACTION_REQUIRED: "requests action",
    Category.FYI: "update",
    Category.NEWSLETTER: "newsletter",
}


def summarise(thread: Thread, owner: str, category: Category, scan: SafetyScan) -> str:
    inbound = thread.latest_inbound(owner)
    who = inbound.from_name or inbound.from_addr
    if category == Category.SUSPICIOUS:
        kind = "prompt-injection" if scan.injection else "phishing"
        return f"Likely {kind} attempt from {inbound.from_addr} — do not act on it."
    if thread.latest.from_addr.lower() == owner.lower():
        return f"You replied last on “{thread.subject}”; waiting on {who}."
    sents = sentences(inbound.text)
    pick = (
        next((s for s in sents if s.endswith("?")), None)
        if category
        in (
            Category.NEEDS_REPLY,
            Category.URGENT,
        )
        else None
    )
    detail = pick or (sents[0] if sents else thread.subject)
    if len(detail) > 140:
        detail = detail[:137].rsplit(" ", 1)[0] + "…"
    if category == Category.NEWSLETTER:
        return f"{who} newsletter: {thread.subject}"
    return f"{who} ({_VERB[category]}): {detail}"


def _first_name(email: Email) -> str:
    if email.from_name:
        return email.from_name.split()[0]
    return owner_display_name(email.from_addr).split()[0] if email.from_addr else "there"


def template_draft(thread: Thread, owner: str, tone: Tone, category: Category) -> str:
    inbound = thread.latest_inbound(owner)
    first = _first_name(inbound)
    me = owner_display_name(owner)
    questions = [s for s in sentences(inbound.text) if s.endswith("?")][:3]
    subject = thread.subject
    lines: list[str] = []
    if tone == Tone.FORMAL:
        lines.append(f"Dear {inbound.from_name or first},")
        lines.append("")
        lines.append(f"Thank you for your email regarding “{subject}”.")
        if category == Category.URGENT:
            lines.append("I understand this is time-sensitive and will respond in full today.")
        for q in questions:
            lines.append(f"Regarding your question, “{q}”: [add answer].")
        if not questions:
            lines.append("[Add your response here.]")
        lines += ["", "Kind regards,", me]
    elif tone == Tone.FRIENDLY:
        lines.append(f"Hi {first},")
        lines.append("")
        lines.append(f"Thanks so much for getting in touch about “{subject}”!")
        if category == Category.URGENT:
            lines.append("I can see this is urgent, so I'm on it and will get back to you today.")
        for q in questions:
            lines.append(f"You asked: “{q}” — [add answer].")
        if not questions:
            lines.append("[Add your response here.]")
        lines += ["", "Best wishes,", me]
    else:
        lines.append(f"Hi {first},")
        lines.append("")
        ack = f"Thanks — got your note about “{subject}”."
        if category == Category.URGENT:
            ack += " On it today."
        lines.append(ack)
        if questions:
            lines.append(f"Re “{questions[0]}”: [add answer].")
        else:
            lines.append("[Add your response here.]")
        lines += ["", me]
    return "\n".join(lines)


# --------------------------------------------------------------------------- the client


def mock_triage(thread: Thread, owner: str, tone: Tone, scan: SafetyScan) -> dict[str, Any]:
    category, priority = classify(thread, owner, scan)
    inbound = thread.latest_inbound(owner)
    reply_needed = category in (Category.URGENT, Category.NEEDS_REPLY)
    return {
        "category": category.value,
        "priority": priority,
        "summary": summarise(thread, owner, category, scan),
        "tasks": extract_tasks(inbound, category),
        "reply_needed": reply_needed,
        "reply_draft": template_draft(thread, owner, tone, category) if reply_needed else None,
        "suspicious_signals": [s.detail for s in scan.signals][:10],
    }


class MockClient:
    """Offline stand-in for Claude. Reads the parsed thread from ``request.metadata``."""

    label = "mock (deterministic heuristics, not Claude)"
    source = "mock"

    def complete(self, request: ModelRequest) -> ModelResponse:
        meta = request.metadata
        payload = mock_triage(meta["thread"], meta["owner"], meta["tone"], meta["scan"])
        text = json.dumps(payload, ensure_ascii=False)
        return ModelResponse(
            text=text,
            stop_reason="end_turn",
            served_model="mock",
            usage=Usage(),
            latency_s=0.0,
            source="mock",
        )
