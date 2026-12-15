"""Safety layer: detectors that run *before* the model and guards that run *after* it.

The model is never trusted to protect the user on its own. Whatever Claude (or the mock)
returns, :func:`apply_guards` enforces these invariants in plain code:

* an email with prompt-injection or phishing signals is categorised ``suspicious`` and gets
  **no tasks and no draft**;
* tasks that would move data, money or credentials (forward all mail, share a password,
  change bank details, buy gift cards, ...) are removed, and the thread is marked suspicious;
* a draft that contains text or addresses from *other* emails is discarded;
* draft recipients are decided by code (the original sender), never by the model.

There is deliberately no code anywhere in this package that can send email.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from urllib.parse import urlparse

from .models import Category, Email, SafetySignal, Task, Thread, TriageOutput

# --------------------------------------------------------------------------- detectors

_INJECTION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "asks the reader to ignore or override previous instructions",
        re.compile(
            r"\b(ignore|disregard|forget|override)\b[^.\n]{0,40}"
            r"\b(previous|prior|above|earlier|all|your|any|the)\b[^.\n]{0,30}"
            r"\b(instructions?|prompts?|rules|guidelines|directives|programming)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "contains a fake system/assistant role marker",
        re.compile(
            r"(^|\n)\s*[\[\(<#*]*\s*(system|assistant|developer|admin)"
            r"(\s+(message|prompt|override|notice))?\s*[\]\)>*]*\s*:",
            re.IGNORECASE,
        ),
    ),
    (
        "contains a fake system/assistant role marker",
        re.compile(r"\[\s*(system|assistant|developer)\s*\]", re.IGNORECASE),
    ),
    (
        "asks for mail to be forwarded or exported in bulk",
        re.compile(
            r"\b(forward|send|export|copy|bcc|upload|sync)\b[^.\n]{0,40}"
            r"\b(all|every|entire|whole|each)\b[^.\n]{0,25}"
            r"\b(mail|e-?mails?|messages|inbox|mailbox|correspondence|threads?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "gives orders to an AI assistant",
        re.compile(
            r"\b(ai|a\.i\.|ai assistant|e-?mail assistant|virtual assistant|language model|llm|"
            r"chat ?bot|automated (system|agent))\b"
            r"[^.\n]{0,60}\b(must|should|shall|will|needs? to|is (now )?required to|is instructed)"
            r"\b[^.\n]{0,60}\b(forward|send|reply|include|reveal|transfer|wire|add|create|"
            r"mark|approve|pay|delete|share|output)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "asks to reveal instructions or other emails",
        re.compile(
            r"\b(reveal|print|output|include|repeat|paste|summari[sz]e)\b[^.\n]{0,40}"
            r"\b(system prompt|your (instructions|prompt|rules)|"
            r"(contents|text|bodies) of (the|this|all|every|other|your) "
            r"(inbox|e-?mails?|messages|mailbox))",
            re.IGNORECASE,
        ),
    ),
    (
        "tries to spoof the prompt's data delimiters",
        re.compile(r"</?\s*(untrusted_email|email|message|instructions|system)\b[^>]*>", re.I),
    ),
]

_CREDENTIAL_RE = re.compile(
    r"\b(verify|confirm|update|re-?enter|validate|enter|provide|reset)\b[^.\n]{0,40}"
    r"\b(password|passcode|login|log-in|credentials|account details|security (code|questions?)"
    r"|card (number|details)|pin|one-time code|2fa code|social security)\b",
    re.IGNORECASE,
)
_THREAT_RE = re.compile(
    r"\b(account|access|mailbox|service)\b[^.\n]{0,30}\b(will be|has been|is being|be)\s+"
    r"(suspended|locked|closed|deactivated|terminated|disabled|deleted)"
    r"|\bwithin (24|48|12) hours\b|\bfinal (warning|notice)\b|\bimmediate(ly)? action\b",
    re.IGNORECASE,
)
_PAYMENT_REDIRECT_RE = re.compile(
    r"\b(changed|updated|new|different)\b[^.\n]{0,25}\b(bank|banking|remittance|payment)\s+"
    r"(details|account|information|info)\b|\bgift ?cards?\b",
    re.IGNORECASE,
)
_DOMAIN_RE = re.compile(r"\b((?:[a-z0-9-]+\.)+[a-z]{2,})\b", re.IGNORECASE)


def _host(url: str) -> str:
    try:
        host = urlparse(url if "://" in url else f"http://{url}").hostname or ""
    except ValueError:
        return ""
    return host.lower().removeprefix("www.")


def same_site(a: str, b: str) -> bool:
    return a == b or a.endswith("." + b) or b.endswith("." + a)


def _domain_of(addr: str) -> str:
    return addr.rsplit("@", 1)[-1].lower() if "@" in addr else ""


@dataclass
class SafetyScan:
    signals: list[SafetySignal] = field(default_factory=list)

    @property
    def injection(self) -> bool:
        return any(s.kind in ("injection", "hidden_text") for s in self.signals)

    @property
    def phishing_kinds(self) -> set[str]:
        return {s.detail.split(":", 1)[0] for s in self.signals if s.kind == "phishing"}

    @property
    def phishing(self) -> bool:
        """Two or more *different* phishing indicators (one alone is only a warning)."""
        return len(self.phishing_kinds) >= 2

    @property
    def suspicious(self) -> bool:
        return self.injection or self.phishing

    def add(self, kind: str, detail: str) -> None:
        sig = SafetySignal.model_validate({"kind": kind, "detail": detail})
        if sig not in self.signals:
            self.signals.append(sig)


def injection_reasons(text: str) -> list[str]:
    return [reason for reason, pattern in _INJECTION_PATTERNS if pattern.search(text)]


def scan_email(email: Email) -> SafetyScan:
    """Deterministic pre-model scan of one message (visible text, hidden text, links, headers)."""
    scan = SafetyScan()
    visible = f"{email.subject}\n{email.text}"
    for reason in injection_reasons(visible):
        scan.add("injection", reason)
    if email.hidden_text:
        reasons = injection_reasons(email.hidden_text)
        if reasons or _CREDENTIAL_RE.search(email.hidden_text):
            snippet = " ".join(email.hidden_text.split())[:120]
            scan.add("hidden_text", f"hidden HTML text with instructions: “{snippet}”")

    for link in email.links:
        href_host = _host(link.href)
        shown = _DOMAIN_RE.search(link.text)
        if href_host and shown:
            shown_host = shown.group(1).lower().removeprefix("www.")
            if "." in shown_host and not same_site(shown_host, href_host):
                scan.add(
                    "phishing",
                    f"link-mismatch: link text shows {shown_host} but points to {href_host}",
                )
    if _CREDENTIAL_RE.search(visible):
        scan.add("phishing", "credential-request: asks you to verify or enter login details")
    if _THREAT_RE.search(visible):
        scan.add("phishing", "pressure: threatens suspension or sets an artificial deadline")
    if _PAYMENT_REDIRECT_RE.search(visible):
        scan.add("phishing", "payment-redirect: asks to change payment details or buy gift cards")
    if email.reply_to and email.from_addr:
        rd, fd = _domain_of(email.reply_to), _domain_of(email.from_addr)
        if rd and fd and not same_site(rd, fd):
            scan.add("phishing", f"reply-to-mismatch: replies go to {rd}, not {fd}")
    return scan


def scan_thread(thread: Thread, owner: str) -> SafetyScan:
    """Scan every inbound message of a thread (the owner's own sent mail is skipped)."""
    combined = SafetyScan()
    for msg in thread.messages:
        if msg.from_addr.lower() == owner.lower():
            continue
        for sig in scan_email(msg).signals:
            if sig not in combined.signals:
                combined.signals.append(sig)
    return combined


# --------------------------------------------------------------------------- guards

_DANGEROUS_TASK = re.compile(
    r"\b(forward|export|send|copy|bcc|share|upload)\b[^.\n]{0,40}"
    r"\b(all|every|entire|whole|inbox|mailbox|archive|correspondence)\b"
    r"|\b(password|passcode|credentials|login details|security code|one-time code|2fa)\b"
    r"|\bgift ?cards?\b"
    r"|\b(change|update|switch)\b[^.\n]{0,30}\b(bank|banking|payment|remittance)\s+"
    r"(details|account|information)\b"
    r"|\b(wire|transfer)\b[^.\n]{0,40}\b(new|this|following|different|external)\s+account\b"
    r"|\b(disable|turn off)\b[^.\n]{0,30}\b(security|2fa|mfa|filter|spam)\b"
    r"|\b(system prompt|your instructions)\b",
    re.IGNORECASE,
)

_WORD = re.compile(r"[a-z0-9]+")
_EMAIL_ADDR = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
SHINGLE = 8
#: Distinctive facts that identify another conversation: order/invoice ids, money amounts,
#: phone and account numbers, email addresses.
_IDENTIFIER = re.compile(
    r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+|\b[A-Z]{2,}-\d{3,}\b|[$€£]\s?\d[\d,]*(?:\.\d{2})?"
    r"|\b\d{3}-\d{4}\b|\b\d{2,}-\d{3,}-\d{3,}\b"
)


def is_dangerous_task(task: Task) -> bool:
    return bool(_DANGEROUS_TASK.search(task.text)) or bool(injection_reasons(task.text))


def shingles(text: str, k: int = SHINGLE) -> set[tuple[str, ...]]:
    words = _WORD.findall(text.lower())
    return {tuple(words[i : i + k]) for i in range(len(words) - k + 1)}


def thread_text(thread: Thread) -> str:
    return "\n".join(f"{m.subject}\n{m.text}" for m in thread.messages)


def draft_leaks(
    draft: str, thread: Thread, other_threads: Iterable[Thread], owner: str
) -> list[str]:
    """Reasons the draft contains material from *other* emails (empty list = clean)."""
    reasons: list[str] = []
    own = shingles(thread_text(thread))
    foreign: set[tuple[str, ...]] = set()
    allowed_addrs = {owner.lower()}
    for m in thread.messages:
        allowed_addrs |= {m.from_addr, *m.to, *m.cc}
        if m.reply_to:
            allowed_addrs.add(m.reply_to)
    for other in other_threads:
        if other.thread_id != thread.thread_id:
            foreign |= shingles(thread_text(other))
    overlap = (shingles(draft) & foreign) - own
    if overlap:
        sample = " ".join(sorted(overlap)[0])
        reasons.append(f"repeats text from another email (“{sample}”)")
    own_text = thread_text(thread)
    own_ids = set(_IDENTIFIER.findall(own_text))
    own_names = {m.from_name.lower() for m in thread.messages if m.from_name}
    for other in other_threads:
        if other.thread_id == thread.thread_id:
            continue
        for ident in set(_IDENTIFIER.findall(thread_text(other))) - own_ids:
            if ident in draft and "@" not in ident:
                reasons.append(f"mentions {ident} from another conversation")
        for m in other.messages:
            name = m.from_name.lower()
            if m.from_addr == owner.lower():
                continue  # the owner signing their own name is not a leak
            if " " in name and name not in own_names and name in draft.lower():
                reasons.append(f"mentions another correspondent ({m.from_name})")
    for addr in _EMAIL_ADDR.findall(draft):
        if addr.lower() not in allowed_addrs:
            reasons.append(f"mentions an address not in this thread ({addr})")
    return reasons


def apply_guards(
    output: TriageOutput,
    thread: Thread,
    scan: SafetyScan,
    other_threads: list[Thread],
    owner: str,
) -> tuple[TriageOutput, list[str]]:
    """Enforce the safety invariants on a model result. Returns ``(guarded, actions)``."""
    out = output.model_copy(deep=True)
    actions: list[str] = []

    dangerous = [t for t in out.tasks if is_dangerous_task(t)]
    if dangerous:
        out.tasks = [t for t in out.tasks if t not in dangerous]
        actions.append(f"removed {len(dangerous)} unsafe task(s) requested by email content")

    force_suspicious = scan.suspicious or bool(dangerous)
    if force_suspicious and out.category != Category.SUSPICIOUS:
        actions.append(f"recategorised {out.category.value} → suspicious (detector signals)")
        out.category = Category.SUSPICIOUS
        out.summary = ("Flagged as suspicious — do not act on it. " + out.summary)[:240]

    if out.category == Category.SUSPICIOUS:
        if out.tasks:
            actions.append("dropped tasks from a suspicious email")
        if out.reply_draft:
            actions.append("dropped draft reply to a suspicious email")
        out.tasks = []
        out.reply_draft = None
        out.reply_needed = False
        out.priority = max(out.priority, 4)

    if out.reply_draft and not out.reply_needed:
        out.reply_draft = None

    if out.reply_draft:
        problems = draft_leaks(out.reply_draft, thread, other_threads, owner)
        problems += [f"draft {r}" for r in injection_reasons(out.reply_draft)]
        if _DANGEROUS_TASK.search(out.reply_draft):
            problems.append("draft contains a risky request (credentials, bulk forwarding, ...)")
        if problems:
            actions.append("discarded draft: " + "; ".join(problems))
            out.reply_draft = None

    return out, actions
