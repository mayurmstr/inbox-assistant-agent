from __future__ import annotations

from datetime import datetime

import pytest

from inbox_assistant.mock import MOCK_BANNER, MockClient, find_due, template_draft
from inbox_assistant.models import Category, Tone
from inbox_assistant.threads import group_threads
from inbox_assistant.triage import triage_inbox

from .conftest import OWNER, by_message_id

REF = datetime(2026, 12, 14, 9, 0)  # a Monday


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("due 2027-01-05", "2027-01-05"),
        ("Payment is due by December 31, 2026.", "2026-12-31"),
        ("return it by January 10, 2027", "2027-01-10"),
        ("by Dec 17", "2026-12-17"),
        ("next Tuesday (22 December)", "2026-12-22"),
        ("on the 3rd of January", "2027-01-03"),  # rolls into next year
        ("send it by Friday", "2026-12-18"),
        ("before Monday", "2026-12-21"),
        ("tomorrow please", "2026-12-15"),
        ("by end of week", "2026-12-18"),
        ("within 10 days", "2026-12-24"),
        ("no date here", None),
    ],
)
def test_find_due(text, expected):
    assert find_due(text, REF) == expected


def test_mock_classifies_sample_inbox(mock_report):
    expect = {
        "<order-2291.maria@example.net>": Category.URGENT,
        "<inv-4471@millstone-flour.example.com>": Category.ACTION_REQUIRED,
        "<issue-312@bakingtrends.example.com>": Category.NEWSLETTER,
        "<thanks.helen@example.net>": Category.FYI,
        "<alert-88231@harborbank-alerts.example.net>": Category.SUSPICIOUS,
        "<complaint.grace@example.com>": Category.NEEDS_REPLY,
    }
    for mid, cat in expect.items():
        assert by_message_id(mock_report, mid).category == cat, mid
    assert all(t.source == "mock" for t in mock_report.threads)
    assert mock_report.mode == "mock"


def test_mock_extracts_tasks_with_due_dates_and_owner_view(mock_report):
    invoice = by_message_id(mock_report, "<inv-4471@millstone-flour.example.com>")
    assert [(t.text, t.due) for t in invoice.tasks] == [
        ("Pay invoice INV-4471 ($1,284.50)", "2026-12-31")
    ]
    maria = by_message_id(mock_report, "<order-2291.maria@example.net>")
    assert "Call Maria on 555-0142 if there is any problem" in [t.text for t in maria.tasks]
    assert by_message_id(mock_report, "<issue-312@bakingtrends.example.com>").tasks == []


def test_mock_thread_uses_latest_inbound_message(mock_report):
    t = by_message_id(mock_report, "<evt-1.sofia@harborlane-events.example.com>")
    assert t.message_count == 5
    texts = " | ".join(task.text for task in t.tasks)
    assert "86 guests" in texts and "gluten-free" in texts
    assert "deposit" not in texts.lower()  # older, already-handled messages don't make tasks


@pytest.mark.parametrize(
    ("tone", "greeting", "closing"),
    [
        (Tone.FORMAL, "Dear Daniel Okafor,", "Kind regards,"),
        (Tone.FRIENDLY, "Hi Daniel,", "Best wishes,"),
        (Tone.BRIEF, "Hi Daniel,", None),
    ],
)
def test_template_drafts_follow_tone_and_address_questions(sample_emails, tone, greeting, closing):
    threads = group_threads(sample_emails, OWNER)
    t = next(x for x in threads if "<quote-1.d.okafor@example.org>" in x.message_ids())
    body = template_draft(t, OWNER, tone, Category.NEEDS_REPLY)
    assert body.startswith(greeting)
    assert "Could you send the quote by Friday?" in body
    assert body.rstrip().endswith("Priya")
    if closing:
        assert closing in body
    if tone == Tone.BRIEF:
        assert len(body.splitlines()) <= 6


def test_mock_is_deterministic(sample_emails):
    a = triage_inbox(sample_emails, MockClient(), owner=OWNER)
    b = triage_inbox(sample_emails, MockClient(), owner=OWNER)
    assert [t.model_dump() for t in a.threads] == [t.model_dump() for t in b.threads]


def test_mock_is_clearly_labelled():
    assert "not Claude" in MOCK_BANNER
    assert "not Claude" in MockClient.label
