from __future__ import annotations

import json

import pytest

from inbox_assistant import cli
from inbox_assistant.llm import ProviderError

from .conftest import ROOT, SAMPLES


def test_triage_table_shows_banner_and_priorities(capsys):
    assert cli.main(["triage", str(SAMPLES), "--mock"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("*** MOCK MODE")
    lines = [ln for ln in out.splitlines() if ln[:2] in {f"{n} " for n in range(1, 6)}]
    assert lines[0].startswith("5 ") and lines[-1].startswith("1 ")
    assert "nothing was sent" in out
    assert "!Suspicious" in out


def test_triage_json_is_machine_readable(capsys):
    assert cli.main(["triage", str(ROOT / "samples/inbox.mbox"), "--mock", "--json"]) == 0
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert data["mode"] == "mock" and len(data["threads"]) == 18
    assert "MOCK MODE" in captured.err


def test_agent_mock_env_var(monkeypatch, capsys):
    monkeypatch.setenv("AGENT_MOCK", "1")
    assert cli.main(["triage", str(SAMPLES), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["mode"] == "mock"


def test_digest_writes_markdown_and_json(tmp_path, capsys):
    out = tmp_path / "sub" / "digest.md"
    assert cli.main(["digest", str(SAMPLES), "--mock", "--out", str(out)]) == 0
    assert out.read_text().startswith("# Inbox digest")
    data = json.loads(out.with_suffix(".json").read_text())
    assert data["threads"][0]["priority"] == 5


def test_draft_command_with_tone(tmp_path, capsys):
    out = tmp_path / "drafts"
    assert (
        cli.main(["draft", str(SAMPLES), "--mock", "--tone", "formal", "--out", str(out), "--json"])
        == 0
    )
    data = json.loads(capsys.readouterr().out)
    assert data["sent"] == 0 and len(data["drafts"]) == 6
    assert "Dear " in (out / sorted(p.name for p in out.iterdir())[0]).read_text()


def test_bad_path_is_a_friendly_error(tmp_path, capsys):
    assert cli.main(["triage", str(tmp_path / "missing"), "--mock"]) == 2
    assert "does not exist" in capsys.readouterr().err


def test_missing_credentials_suggest_login_or_mock(monkeypatch, capsys):
    monkeypatch.delenv("AGENT_MOCK", raising=False)

    class NoAuth:
        label = "x"
        source = "claude"

        def complete(self, request):
            raise ProviderError("auth", "no usable Claude credentials. Run `ant auth login` ...")

    monkeypatch.setattr(cli, "make_client", lambda mock: NoAuth())
    assert cli.main(["triage", str(SAMPLES)]) == 2
    err = capsys.readouterr().err
    assert "ant auth login" in err


def test_invalid_tone_rejected():
    with pytest.raises(SystemExit):
        cli.main(["draft", str(SAMPLES), "--tone", "rude"])
