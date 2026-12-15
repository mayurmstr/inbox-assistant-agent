from __future__ import annotations

from datetime import UTC, datetime

from inbox_assistant.models import Email, Thread
from inbox_assistant.threads import group_threads, normalise_subject

from .conftest import OWNER


def _thread_of(threads: list[Thread], mid: str) -> Thread:
    return next(t for t in threads if mid in t.message_ids())


def test_sample_inbox_groups_into_18_conversations(sample_emails):
    threads = group_threads(sample_emails, OWNER)
    assert len(threads) == 18


def test_long_thread_grouped_by_headers_in_date_order(sample_emails):
    threads = group_threads(sample_emails, OWNER)
    t = _thread_of(threads, "<evt-1.sofia@harborlane-events.example.com>")
    assert len(t.messages) == 5
    assert [m.message_id for m in t.messages][-1] == "<evt-5.sofia@harborlane-events.example.com>"
    assert t.subject == "Holiday party catering - Harbor Lane Events"
    assert t.latest_inbound(OWNER).from_addr == "sofia@harborlane-events.example.com"


def _mail(mid, sender, subject, day, to=("owner@example.com",), **kw) -> Email:
    return Email(
        message_id=mid,
        from_addr=sender,
        to=list(to),
        subject=subject,
        date=datetime(2026, 12, day, tzinfo=UTC),
        **kw,
    )


def test_subject_fallback_needs_a_shared_participant():
    emails = [
        _mail("<a@x>", "ann@example.com", "Invoice question", 1),
        _mail("<b@x>", "ann@example.com", "RE: Invoice question", 2),  # no headers, same sender
        _mail("<c@x>", "bob@example.org", "Invoice question", 3),  # different sender
    ]
    threads = group_threads(emails, "owner@example.com")
    assert sorted(len(t.messages) for t in threads) == [1, 2]


def test_reply_to_missing_parent_still_joins_siblings():
    emails = [
        _mail("<r1@x>", "ann@example.com", "Re: plan", 1, in_reply_to="<gone@x>"),
        _mail("<r2@x>", "bob@example.org", "Re: plan v2", 2, references=["<gone@x>"]),
    ]
    assert len(group_threads(emails, "owner@example.com")) == 1


def test_normalise_subject():
    assert normalise_subject("Re: FW: Fwd[2]:  Hello   World") == "hello world"
    assert normalise_subject("AW: Sv: test") == "test"
