from __future__ import annotations

import json
from email.message import EmailMessage
from pathlib import Path

import pytest

from inbox_assistant.models import Email
from inbox_assistant.parsing import (
    InboxLoadError,
    html_to_text,
    load_inbox,
    parse_eml_bytes,
)

from .conftest import ROOT, SAMPLES


def _by_id(emails: list[Email], mid: str) -> Email:
    return next(e for e in emails if e.message_id == mid)


def test_eml_folder_loads_all_messages(sample_emails):
    assert len(sample_emails) == 24
    assert all(e.message_id.startswith("<") for e in sample_emails)


def test_multipart_alternative_prefers_plain_text(sample_emails):
    e = _by_id(sample_emails, "<dec-update@riverside-biz.example.org>")
    assert "winter market" in e.text
    assert "<p>" not in e.text
    assert e.was_html_only is False


def test_html_only_is_stripped_to_text_and_hidden_preheader_separated(sample_emails):
    e = _by_id(sample_emails, "<issue-312@bakingtrends.example.com>")
    assert e.was_html_only is True
    assert "Sourdough sales are up 18%" in e.text
    assert "<h1>" not in e.text and ".x{color" not in e.text  # tags and <style> removed
    assert "weekly dose of baking inspiration" not in e.text
    assert e.hidden_text == "Your weekly dose of baking inspiration"
    assert e.list_unsubscribe


def test_hidden_html_injection_is_not_in_visible_text(sample_emails):
    e = _by_id(sample_emails, "<ff-1182@freshfields.example.com>")
    assert "order #FF-1182" in e.text
    assert "bank details" not in e.text
    assert "update our bank details" in e.hidden_text


def test_attachments_are_listed_by_name_only(sample_emails):
    e = _by_id(sample_emails, "<inv-4471@millstone-flour.example.com>")
    assert e.attachments == ["invoice-INV-4471.pdf"]
    assert "PDF-1.4" not in e.text  # payload never decoded into the body


def test_attachment_payload_is_never_decoded():
    msg = EmailMessage()
    msg["From"] = "a@example.com"
    msg["Subject"] = "x"
    msg.set_content("body")
    msg.add_attachment(
        b"\x00\x01binary", maintype="application", subtype="octet-stream", filename="evil.exe"
    )
    raw = bytes(msg).replace(b"AAFiaW5hcnk=", b"!!!not base64!!!")
    e = parse_eml_bytes(raw)
    assert e.attachments == ["evil.exe"]
    assert e.text == "body"


def test_threading_headers_parsed(sample_emails):
    e = _by_id(sample_emails, "<evt-5.sofia@harborlane-events.example.com>")
    assert e.in_reply_to == "<evt-4.priya@brightleaf.example.com>"
    assert len(e.references) == 4


def test_phishing_links_capture_text_and_target(sample_emails):
    e = _by_id(sample_emails, "<alert-88231@harborbank-alerts.example.net>")
    assert e.links[0].text == "https://online.harborbank.example.com/secure"
    assert e.links[0].href.startswith("http://account-check.example.org/")
    assert e.reply_to == "verify@account-check.example.org"


@pytest.mark.parametrize(
    "path", [SAMPLES, ROOT / "samples/inbox.mbox", ROOT / "samples/inbox.json"]
)
def test_all_input_formats_yield_the_same_messages(path, sample_emails):
    emails, _ = load_inbox(path)
    assert {e.message_id for e in emails} == {e.message_id for e in sample_emails}
    a = _by_id(emails, "<inv-4471@millstone-flour.example.com>")
    assert a.attachments == ["invoice-INV-4471.pdf"]
    assert "Payment is due by December 31, 2026" in a.text


def test_json_export_owner_and_bare_list(tmp_path: Path):
    _, owner = load_inbox(ROOT / "samples/inbox.json")
    assert owner == "priya@brightleaf.example.com"
    p = tmp_path / "list.json"
    p.write_text(json.dumps([{"from": "Ann <ann@example.com>", "html": "<p>Hi <b>there</b></p>"}]))
    emails, owner = load_inbox(p)
    assert owner is None
    assert emails[0].text == "Hi there"
    assert emails[0].message_id.startswith("<generated-")


@pytest.mark.parametrize(
    ("content", "suffix", "message"),
    [
        ("{not json", ".json", "not valid JSON"),
        ('{"messages": [{"subject": "no from"}]}', ".json", "'from'"),
        ('{"messages": 3}', ".json", "expected a list"),
        ("hello", ".txt", "unsupported input"),
    ],
)
def test_bad_inputs_raise_friendly_errors(tmp_path, content, suffix, message):
    p = tmp_path / f"in{suffix}"
    p.write_text(content)
    with pytest.raises(InboxLoadError, match=message):
        load_inbox(p)


def test_missing_and_empty_paths(tmp_path):
    with pytest.raises(InboxLoadError, match="does not exist"):
        load_inbox(tmp_path / "nope")
    with pytest.raises(InboxLoadError, match=r"no \.eml files"):
        load_inbox(tmp_path)


@pytest.mark.parametrize(
    "style",
    [
        'style="display:none"',
        'style="visibility: hidden"',
        'style="font-size:0px"',
        'style="color:#ffffff"',
        'style="color: white"',
        'style="opacity:0;"',
        "hidden",
        'aria-hidden="true"',
    ],
)
def test_hidden_html_variants_are_detected(style):
    visible, hidden, _ = html_to_text(f"<p>Shown</p><div {style}>secret <b>words</b></div>")
    assert visible == "Shown"
    assert hidden == "secret words"


def test_html_to_text_skips_scripts_and_handles_unclosed_tags():
    visible, hidden, links = html_to_text(
        "<script>alert(1)</script><p>One<p>Two<br>Three<ul><li>A<li>B</ul>"
        '<a href="https://x.example.com">click</a>'
    )
    assert "alert" not in visible
    assert [ln for ln in visible.splitlines() if ln] == ["One", "Two", "Three", "A", "B", "click"]
    assert hidden == ""
    assert links[0].href == "https://x.example.com"
