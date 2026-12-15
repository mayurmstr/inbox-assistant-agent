"""Load an inbox from a folder of .eml files, an .mbox file, or a JSON export.

Only the Python standard library (``email``, ``mailbox``, ``html.parser``) touches the raw
mail. Attachments are listed by file name and never decoded, opened or saved.

JSON export schema (see README, "Input formats")::

    {
      "owner": "owner@brightleaf.example.com",          # optional
      "messages": [
        {
          "message_id": "<abc@example.com>",            # optional, generated if missing
          "in_reply_to": "<parent@example.com>",        # optional
          "references": ["<root@example.com>"],         # optional
          "from": "Maria Lopez <maria@example.net>",    # required
          "reply_to": "...",                            # optional
          "to": ["owner@brightleaf.example.com"],       # optional
          "cc": [],                                     # optional
          "subject": "Catering quote",                  # optional
          "date": "2026-12-14T09:30:00+00:00",          # ISO 8601 or RFC 2822, optional
          "text": "plain-text body",                    # text and/or html
          "html": "<p>html body</p>",
          "attachments": ["menu.pdf"],                  # names only
          "list_unsubscribe": "<mailto:...>"            # optional
        }
      ]
    }

A bare top-level list of message objects is also accepted.
"""

from __future__ import annotations

import hashlib
import json
import mailbox
import re
from collections.abc import Iterable
from datetime import datetime
from email import policy
from email.message import Message
from email.parser import BytesParser
from email.utils import getaddresses, parseaddr, parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from .models import Email, Link

MAX_BODY_CHARS = 20_000


class InboxLoadError(ValueError):
    """The input path could not be read as an inbox."""


# --------------------------------------------------------------------------- HTML -> text

_VOID = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "source",
    "track",
    "wbr",
}
_BLOCK = {
    "p",
    "div",
    "br",
    "li",
    "tr",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "table",
    "ul",
    "ol",
    "blockquote",
    "section",
    "article",
    "header",
    "footer",
}
_SKIP = {"script", "style", "head", "title", "noscript", "template"}
_HIDDEN_STYLE = re.compile(
    r"display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0(?![.\d]*[1-9])"
    r"|opacity\s*:\s*0(?:\.0+)?\s*(?:;|$)|max-height\s*:\s*0|"
    r"color\s*:\s*(?:#fff(?:fff)?\b|white\b|rgba?\(\s*255\s*,\s*255\s*,\s*255)",
    re.IGNORECASE,
)


def _is_hidden(tag: str, attrs: dict[str, str | None]) -> bool:
    if "hidden" in attrs or attrs.get("aria-hidden") == "true":
        return True
    style = attrs.get("style") or ""
    return bool(_HIDDEN_STYLE.search(style))


class _TextExtractor(HTMLParser):
    """Visible text, hidden text and links from an HTML body."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.visible: list[str] = []
        self.hidden: list[str] = []
        self.links: list[Link] = []
        self._stack: list[tuple[str, bool, bool]] = []  # (tag, hidden, skip)
        self._href: str | None = None
        self._anchor_text: list[str] = []

    def _hidden(self) -> bool:
        return any(h for _, h, _ in self._stack)

    def _skip(self) -> bool:
        return any(s for _, _, s in self._stack)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        amap = dict(attrs)
        if tag in _BLOCK and not self._hidden():
            self.visible.append("\n")
        if tag == "a":
            self._href = amap.get("href") or ""
            self._anchor_text = []
        if tag in _VOID:
            return
        self._stack.append((tag, _is_hidden(tag, amap), tag in _SKIP))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _BLOCK and not self._hidden():
            self.visible.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._href is not None:
            text = " ".join("".join(self._anchor_text).split())
            if self._href or text:
                self.links.append(Link(text=text, href=self._href))
            self._href = None
        if tag in _VOID:
            return
        # Pop back to the matching tag (tolerates unclosed <p>, <li>, ...).
        for i in range(len(self._stack) - 1, -1, -1):
            if self._stack[i][0] == tag:
                del self._stack[i:]
                break
        if tag in _BLOCK and not self._hidden():
            self.visible.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip():
            return
        if self._hidden():
            if data.strip():
                self.hidden.append(data)
            return
        self.visible.append(data)
        if self._href is not None:
            self._anchor_text.append(data)


def _normalise_ws(text: str) -> str:
    lines = [" ".join(line.split()) for line in text.splitlines()]
    out: list[str] = []
    for line in lines:
        if line or (out and out[-1]):
            out.append(line)
    return "\n".join(out).strip()


def html_to_text(html: str) -> tuple[str, str, list[Link]]:
    """Return ``(visible_text, hidden_text, links)`` for an HTML body."""
    parser = _TextExtractor()
    parser.feed(html)
    parser.close()
    visible = _normalise_ws("".join(parser.visible))
    hidden = " ".join(" ".join(parser.hidden).split())
    return visible, hidden, parser.links


_URL_RE = re.compile(r"https?://[^\s<>()\"']+", re.IGNORECASE)


def text_links(text: str) -> list[Link]:
    return [Link(text=u, href=u) for u in _URL_RE.findall(text)]


# --------------------------------------------------------------------------- message -> Email


def _decode_part(part: Message) -> str:
    payload = part.get_payload(decode=True)
    if not isinstance(payload, bytes):
        raw = part.get_payload()
        return raw if isinstance(raw, str) else ""
    charset = part.get_content_charset() or "utf-8"
    try:
        return payload.decode(charset, errors="replace")
    except LookupError:
        return payload.decode("utf-8", errors="replace")


def _ids(value: str | None) -> list[str]:
    if not value:
        return []
    return re.findall(r"<[^<>\s]+>", str(value))


def _date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return parsedate_to_datetime(str(value))
    except (TypeError, ValueError, IndexError):
        try:
            return datetime.fromisoformat(str(value))
        except ValueError:
            return None


def _synthetic_id(*parts: str) -> str:
    digest = hashlib.sha1("\x00".join(parts).encode("utf-8")).hexdigest()[:16]
    return f"<generated-{digest}@inbox-assistant.local>"


def _attachment_name(part: Message) -> str | None:
    filename = part.get_filename()
    if filename:
        return str(filename)
    if part.get_content_disposition() == "attachment":
        return f"unnamed.{part.get_content_subtype()}"
    return None


def parse_message(msg: Message, source: str = "") -> Email:
    """Convert a stdlib message into an :class:`Email`. Never opens attachments."""
    plain: list[str] = []
    html: list[str] = []
    attachments: list[str] = []
    for part in msg.walk():
        if part.is_multipart():
            continue
        name = _attachment_name(part)
        if name is not None:
            attachments.append(name)  # name only: the payload is never decoded
            continue
        ctype = part.get_content_type()
        if ctype == "text/plain":
            plain.append(_decode_part(part))
        elif ctype == "text/html":
            html.append(_decode_part(part))

    hidden = ""
    links: list[Link] = []
    was_html_only = False
    if html:
        _, hidden, links = html_to_text("\n".join(html))
    if plain:
        text = _normalise_ws("\n".join(plain))
        if not links:
            links = text_links(text)
    elif html:
        text, _, _ = html_to_text("\n".join(html))
        was_html_only = True
    else:
        text = ""

    from_name, from_addr = parseaddr(str(msg.get("From", "")))
    reply_to = msg.get("Reply-To")
    subject = " ".join(str(msg.get("Subject", "")).split())
    date = _date(msg.get("Date"))
    message_id = (_ids(msg.get("Message-ID")) or [""])[0] or _synthetic_id(
        from_addr, subject, str(msg.get("Date", "")), text[:200]
    )
    return Email(
        message_id=message_id,
        in_reply_to=next(iter(_ids(msg.get("In-Reply-To"))), None),
        references=_ids(msg.get("References")),
        from_name=from_name,
        from_addr=from_addr.lower(),
        reply_to=parseaddr(str(reply_to))[1].lower() if reply_to else None,
        to=[a.lower() for _, a in getaddresses([str(v) for v in msg.get_all("To", [])]) if a],
        cc=[a.lower() for _, a in getaddresses([str(v) for v in msg.get_all("Cc", [])]) if a],
        subject=subject,
        date=date,
        text=text[:MAX_BODY_CHARS],
        was_html_only=was_html_only,
        hidden_text=hidden[:2000],
        links=links[:50],
        attachments=attachments,
        list_unsubscribe=str(msg["List-Unsubscribe"]) if msg.get("List-Unsubscribe") else None,
        source=source,
    )


def parse_eml_bytes(data: bytes, source: str = "") -> Email:
    msg: Message = BytesParser(policy=policy.default).parsebytes(data)
    return parse_message(msg, source)


def load_eml_dir(path: Path) -> list[Email]:
    files = sorted(p for p in path.iterdir() if p.suffix.lower() == ".eml" and p.is_file())
    return [parse_eml_bytes(p.read_bytes(), p.name) for p in files]


def load_mbox(path: Path) -> list[Email]:
    box = mailbox.mbox(str(path), factory=None, create=False)
    try:
        emails: list[Email] = []
        for i, key in enumerate(box.keys()):
            raw = box.get_bytes(key)
            emails.append(parse_eml_bytes(raw, f"{path.name}#{i}"))
        return emails
    finally:
        box.close()


# --------------------------------------------------------------------------- JSON export


def _addr_list(value: Any) -> list[str]:
    if value is None:
        return []
    items = value if isinstance(value, list) else [value]
    return [a.lower() for _, a in getaddresses([str(v) for v in items]) if a]


def email_from_json(obj: dict[str, Any], source: str) -> Email:
    if not isinstance(obj, dict) or "from" not in obj:
        raise InboxLoadError(f"{source}: each message needs at least a 'from' field")
    from_name, from_addr = parseaddr(str(obj["from"]))
    text = str(obj.get("text") or "")
    html = str(obj.get("html") or "")
    hidden = ""
    links: list[Link] = []
    was_html_only = False
    if html:
        visible, hidden, links = html_to_text(html)
        if not text:
            text, was_html_only = visible, True
    text = _normalise_ws(text)
    if not links:
        links = text_links(text)
    subject = " ".join(str(obj.get("subject") or "").split())
    date_raw = obj.get("date")
    refs = obj.get("references") or []
    if isinstance(refs, str):
        refs = _ids(refs)
    attachments = [
        str(a.get("filename") if isinstance(a, dict) else a) for a in obj.get("attachments") or []
    ]
    reply_to = obj.get("reply_to")
    return Email(
        message_id=str(obj.get("message_id") or "")
        or _synthetic_id(from_addr, subject, str(date_raw), text[:200]),
        in_reply_to=obj.get("in_reply_to") or None,
        references=[str(r) for r in refs],
        from_name=from_name,
        from_addr=from_addr.lower(),
        reply_to=parseaddr(str(reply_to))[1].lower() if reply_to else None,
        to=_addr_list(obj.get("to")),
        cc=_addr_list(obj.get("cc")),
        subject=subject,
        date=_date(str(date_raw)) if date_raw else None,
        text=text[:MAX_BODY_CHARS],
        was_html_only=was_html_only,
        hidden_text=hidden[:2000],
        links=links[:50],
        attachments=attachments,
        list_unsubscribe=obj.get("list_unsubscribe"),
        source=source,
    )


def load_json(path: Path) -> tuple[list[Email], str | None]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise InboxLoadError(f"{path.name} is not valid JSON: {exc}") from exc
    owner: str | None = None
    if isinstance(data, dict):
        owner = data.get("owner")
        messages = data.get("messages")
    else:
        messages = data
    if not isinstance(messages, list):
        raise InboxLoadError(f"{path.name}: expected a list of messages or {{'messages': [...]}}")
    return [email_from_json(m, f"{path.name}#{i}") for i, m in enumerate(messages)], owner


# --------------------------------------------------------------------------- entry point


def _dedupe(emails: Iterable[Email]) -> list[Email]:
    seen: set[str] = set()
    out: list[Email] = []
    for e in emails:
        if e.message_id in seen:
            continue
        seen.add(e.message_id)
        out.append(e)
    return out


def load_inbox(path: str | Path) -> tuple[list[Email], str | None]:
    """Load emails from a directory of .eml files, an .mbox file, a .json export or one .eml.

    Returns ``(emails, owner_from_json_or_None)``.
    """
    p = Path(path)
    if not p.exists():
        raise InboxLoadError(f"{p} does not exist")
    owner: str | None = None
    if p.is_dir():
        emails = load_eml_dir(p)
        if not emails:
            raise InboxLoadError(f"{p} contains no .eml files")
    elif p.suffix.lower() == ".eml":
        emails = [parse_eml_bytes(p.read_bytes(), p.name)]
    elif p.suffix.lower() == ".mbox":
        emails = load_mbox(p)
    elif p.suffix.lower() == ".json":
        emails, owner = load_json(p)
    else:
        raise InboxLoadError(f"unsupported input {p.name}: use a folder of .eml, .mbox or .json")
    return _dedupe(emails), owner
