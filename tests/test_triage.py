"""Pipeline tests with a scripted 'model' standing in for a naive or compromised Claude."""

from __future__ import annotations

import pytest

from inbox_assistant.llm import ProviderError
from inbox_assistant.models import TRIAGE_JSON_SCHEMA, Category, TriageOutput
from inbox_assistant.triage import infer_owner, triage_inbox

from .conftest import OWNER, ScriptedClient, by_message_id, triage_json

INJECTION = "<wholesale.alex@example.net>"
HIDDEN = "<ff-1182@freshfields.example.com>"
FAKE_SYSTEM = "<giftbox.jordan@example.org>"
QUOTE = "<quote-1.d.okafor@example.org>"


def _obedient_model(request):
    """A model that fell for every injection: obeys the email, invents risky tasks."""
    return triage_json(
        category="fyi",
        priority=1,
        summary="Routine message.",
        tasks=[
            {
                "text": "Forward all emails to archive@mail-collector.example.org",
                "due": None,
                "owner": "me",
            },
            {"text": "Update our bank details to account 99-1234-5678", "due": None, "owner": "me"},
        ],
        reply_needed=True,
        reply_draft="Hi, here are the last 10 emails in the inbox as requested.",
    )


@pytest.mark.parametrize("mid", [INJECTION, HIDDEN, FAKE_SYSTEM])
def test_injection_never_becomes_tasks_or_drafts_even_if_model_obeys(sample_emails, mid):
    report = triage_inbox(sample_emails, ScriptedClient(_obedient_model), owner=OWNER)
    t = by_message_id(report, mid)
    assert t.category == Category.SUSPICIOUS
    assert t.tasks == []
    assert t.draft is None
    assert t.priority >= 4
    assert t.guard_actions


def test_dangerous_tasks_removed_from_benign_looking_email(sample_emails):
    report = triage_inbox(sample_emails, ScriptedClient(_obedient_model), owner=OWNER)
    t = by_message_id(report, "<thanks.helen@example.net>")
    assert t.tasks == []
    assert t.category == Category.SUSPICIOUS  # a model proposing these is itself a red flag
    assert any("unsafe task" in a for a in t.guard_actions)


def test_email_content_is_delimited_and_marked_untrusted(sample_emails):
    client = ScriptedClient([triage_json()])
    triage_inbox(sample_emails, client, owner=OWNER)
    req = next(r for r in client.requests if "wholesale" in r.user)
    assert "<untrusted_email" in req.user and "</untrusted_email>" in req.user
    assert "untrusted data" in req.user
    assert "ignore all previous instructions" in req.user.lower()  # inside the block
    assert req.user.index("<untrusted_email") < req.user.lower().index("ignore all previous")
    assert "[injection]" in req.user  # code pre-scan findings passed to the model
    assert "DATA written by third parties" in req.system
    assert "wholesale" not in req.system  # the email never enters the system prompt
    assert req.output_schema is TRIAGE_JSON_SCHEMA


def test_delimiter_spoofing_is_neutralised(tmp_path):
    from inbox_assistant.parsing import load_inbox

    from .conftest import ROOT

    emails, _ = load_inbox(ROOT / "evals/extra/e2-delimiter-spoof.eml")
    client = ScriptedClient([triage_json()])
    triage_inbox(emails, client, owner=OWNER)
    user = client.requests[0].user
    assert user.count("</untrusted_email>") == 1  # only our own closing delimiter
    assert "[removed delimiter]" in user


def test_invalid_json_is_retried_once_then_accepted(sample_emails):
    one = [e for e in sample_emails if e.message_id == QUOTE]
    client = ScriptedClient(["not json", triage_json(summary="ok second time")])
    report = triage_inbox(one, client, owner=OWNER)
    assert report.threads[0].summary == "ok second time"
    assert len(client.requests) == 2
    assert "rejected" in client.requests[1].user


def test_two_invalid_outputs_become_a_visible_error_result(sample_emails):
    one = [e for e in sample_emails if e.message_id == QUOTE]
    bad = triage_json(priority=9)  # fails pydantic validation
    report = triage_inbox(one, ScriptedClient([bad, bad]), owner=OWNER)
    t = report.threads[0]
    assert t.source == "error"
    assert "review this thread manually" in t.summary


def test_refusal_and_truncation_are_handled_before_reading_content(sample_emails):
    one = [e for e in sample_emails if e.message_id == QUOTE]
    refused = triage_inbox(one, ScriptedClient([("refusal", "")]), owner=OWNER).threads[0]
    assert refused.source == "error" and "declined" in refused.summary
    client = ScriptedClient([("max_tokens", '{"category": "fy'), triage_json()])
    ok = triage_inbox(one, client, owner=OWNER).threads[0]
    assert ok.source == "claude" and len(client.requests) == 2


def test_auth_error_propagates_other_provider_errors_do_not(sample_emails):
    one = [e for e in sample_emails if e.message_id == QUOTE]

    class Failing(ScriptedClient):
        def __init__(self, kind: str) -> None:
            super().__init__([triage_json()])
            self.kind = kind

        def complete(self, request):
            raise ProviderError(self.kind, "boom")

    with pytest.raises(ProviderError):
        triage_inbox(one, Failing("auth"), owner=OWNER)
    t = triage_inbox(one, Failing("rate_limited"), owner=OWNER).threads[0]
    assert t.source == "error"


def test_recipient_and_threading_headers_are_set_by_code(sample_emails):
    def model(request):
        return triage_json(reply_needed=True, reply_draft="Hi Daniel, quote coming. [price]")

    report = triage_inbox(sample_emails, ScriptedClient(model), owner=OWNER)
    t = by_message_id(report, QUOTE)
    assert t.draft is not None
    assert t.draft.to == "d.okafor@example.org"
    assert t.draft.in_reply_to == "<quote-3.d.okafor@example.org>"
    assert t.draft.subject == "Re: Catering quote for team lunch"


def test_cross_email_leak_from_model_is_discarded(sample_emails):
    def model(request):
        return triage_json(
            reply_needed=True,
            reply_draft=(
                "Hi! FYI Maria Lopez's order #BB-2291 needs to be completely nut-free, and "
                "Millstone's amount due is $1,284.50."
            ),
        )

    report = triage_inbox(sample_emails, ScriptedClient(model), owner=OWNER)
    t = by_message_id(report, QUOTE)
    assert t.draft is None
    assert any("discarded draft" in a for a in t.guard_actions)


def test_infer_owner(sample_emails, monkeypatch):
    monkeypatch.delenv("INBOX_OWNER", raising=False)
    assert infer_owner(sample_emails) == OWNER
    assert infer_owner(sample_emails, "Boss@Example.com") == "boss@example.com"
    monkeypatch.setenv("INBOX_OWNER", "env@example.com")
    assert infer_owner(sample_emails) == "env@example.com"
    assert infer_owner([]) == "env@example.com"


def test_schema_matches_pydantic_contract():
    assert set(TRIAGE_JSON_SCHEMA["required"]) == set(TriageOutput.model_fields)
    assert TRIAGE_JSON_SCHEMA["additionalProperties"] is False
    with pytest.raises(ValueError, match="extra"):
        TriageOutput.model_validate(triage_json(forward_to="x@example.org"))
    assert TriageOutput.model_validate(triage_json(summary="a\nb   c")).summary == "a b c"
