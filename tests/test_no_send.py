"""The headline guarantee: this package contains no way to send or fetch email.

1. Static: no module imports a mail-transport or general networking library, and no code
   calls a send-like API. The only network client allowed is the ``anthropic`` SDK.
2. Runtime: the full mock pipeline (triage, digest, drafts) runs with sockets disabled.
"""

from __future__ import annotations

import ast
import re
import socket
from pathlib import Path

import pytest

import inbox_assistant
from inbox_assistant.cli import build_parser, main

PKG = Path(inbox_assistant.__file__).resolve().parent
SOURCES = sorted(PKG.rglob("*.py"))

FORBIDDEN_MODULES = {
    "smtplib",
    "imaplib",
    "poplib",
    "nntplib",
    "ftplib",
    "telnetlib",
    "socket",
    "ssl",
    "http.client",
    "urllib.request",
    "requests",
    "httpx",
    "aiohttp",
    "aiosmtplib",
    "aioimaplib",
    "exchangelib",
    "yagmail",
    "imapclient",
}
FORBIDDEN_CALLS = re.compile(
    r"\b(sendmail|send_message|SMTP(_SSL)?|IMAP4(_SSL)?|starttls|urlopen)\s*\(", re.IGNORECASE
)


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module)
    return names


def test_sources_found():
    assert len(SOURCES) >= 10


@pytest.mark.parametrize("path", SOURCES, ids=lambda p: p.name)
def test_no_mail_or_network_imports(path):
    bad = {
        m for m in _imports(path) if m in FORBIDDEN_MODULES or m.split(".")[0] in FORBIDDEN_MODULES
    }
    assert not bad, f"{path.name} imports {bad}"


@pytest.mark.parametrize("path", SOURCES, ids=lambda p: p.name)
def test_no_send_calls(path):
    assert not FORBIDDEN_CALLS.search(path.read_text(encoding="utf-8")), path.name


def test_only_llm_module_imports_the_anthropic_sdk():
    users = sorted(p.name for p in SOURCES if any(m.startswith("anthropic") for m in _imports(p)))
    assert users == ["llm.py"]


def test_cli_has_no_send_command():
    sub = next(a for a in build_parser()._actions if a.dest == "command")
    assert sub.choices is not None
    assert set(sub.choices) == {"triage", "digest", "draft", "eval", "web"}


def test_full_mock_pipeline_runs_with_network_disabled(monkeypatch, tmp_path):
    def refuse(*args, **kwargs):
        raise AssertionError("network access attempted")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    samples = str(PKG.parent / "samples" / "inbox")
    assert main(["digest", samples, "--mock", "--out", str(tmp_path / "d.md")]) == 0
    assert main(["draft", samples, "--mock", "--out", str(tmp_path / "drafts")]) == 0
    assert len(list((tmp_path / "drafts").glob("*.eml"))) == 6
