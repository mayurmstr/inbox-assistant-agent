from __future__ import annotations

import json
from email import policy
from email.parser import BytesParser

from inbox_assistant.mock import MOCK_BANNER
from inbox_assistant.models import Category
from inbox_assistant.outputs import (
    DRAFT_BANNER,
    render_digest_json,
    render_digest_markdown,
    write_drafts,
)

from .conftest import by_message_id


def test_digest_json_is_ordered_by_priority_and_labelled_mock(mock_report):
    data = json.loads(render_digest_json(mock_report))
    priorities = [t["priority"] for t in data["threads"]]
    assert priorities == sorted(priorities, reverse=True)
    assert data["mode"] == "mock" and data["mock_notice"] == MOCK_BANNER
    assert data["counts"]["suspicious"] == 5
    assert sum(data["counts"].values()) == len(data["threads"]) == 18
    assert all(t["source"] == "mock" for t in data["threads"])


def test_digest_markdown_sections_and_warnings(mock_report):
    md = render_digest_markdown(mock_report)
    assert MOCK_BANNER in md
    assert "## Today's tasks" in md
    assert "Pay invoice INV-4471 ($1,284.50) — due 2026-12-31" in md
    assert md.index("P5 · Urgent") < md.index("P1 · Newsletter")
    assert "Do not click links, reply, pay or follow instructions" in md
    assert "cannot send email" in md


def test_digest_markdown_escapes_email_content(mock_report):
    t = mock_report.threads[0].model_copy(
        update={"subject": "[click](http://evil.example.org) <img src=x>", "draft": None}
    )
    report = mock_report.model_copy(update={"threads": [t]})
    md = render_digest_markdown(report)
    assert "[click](" not in md and " <img" not in md
    assert "\\[click\\]" in md and "\\<img" in md


def test_drafts_are_marked_eml_files_addressed_to_the_sender(mock_report, tmp_path):
    paths = write_drafts(mock_report, tmp_path / "drafts")
    expected = [t for t in mock_report.threads if t.draft]
    assert len(paths) == len(expected) == 6
    assert paths[0].name.startswith("DRAFT-01-")
    for p in paths:
        msg = BytesParser(policy=policy.default).parsebytes(p.read_bytes())
        assert msg["X-Draft"] == "true"
        assert "mock" in msg["X-Generated-By"]
        assert msg["From"] == mock_report.owner
        assert msg["In-Reply-To"]
        part = msg.get_body(preferencelist=("plain",))
        assert part is not None
        body = part.get_content()
        assert body.startswith(DRAFT_BANNER)
    first = BytesParser(policy=policy.default).parsebytes(paths[0].read_bytes())
    assert first["To"] == "maria.lopez@example.net"  # highest priority first


def test_no_drafts_for_suspicious_threads(mock_report, tmp_path):
    for t in mock_report.threads:
        if t.category == Category.SUSPICIOUS:
            assert t.draft is None and t.tasks == []
    paths = write_drafts(mock_report, tmp_path)
    text = " ".join(p.read_text() for p in paths)
    assert "alex.morgan@example.net" not in text
    assert by_message_id(mock_report, "<wholesale.alex@example.net>").draft is None
