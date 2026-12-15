# Contributing

Thanks for helping improve inbox-assistant-agent.

## Setup

```bash
make install     # Python 3.11+; creates .venv and installs dev + web extras
make lint        # ruff check + ruff format --check
make typecheck   # mypy (strict)
make test        # offline tests; no network, no API key
make eval        # mock-mode eval; the exit code is the CI gate
```

## Ground rules

- **Never add a way to send, forward or fetch email.** No SMTP, IMAP, POP, Graph or Gmail
  clients, and no general HTTP clients in the package. `tests/test_no_send.py` enforces this;
  do not weaken it. The only network dependency is the `anthropic` SDK in `inbox_assistant/llm.py`.
- **Email content is untrusted data.** It goes into the user turn inside `<untrusted_email>`
  blocks, never into the system prompt. Every safety rule must also be enforced in code
  (`inbox_assistant/safety.py`), not only in the prompt.
- **New safety guard → a known-bad and a known-good test.** Show that the guard catches the
  attack and does not flag a benign lookalike (see `tests/test_safety.py`).
- **No network or API keys in tests.** The real Claude path is tested with real SDK types and a
  fake transport (`tests/test_anthropic_client.py`).
- **Never present mock output as Claude output.** Mock results carry `source: "mock"` and a
  visible banner in the CLI, digest, web UI and eval report.
- **Sample data is synthetic.** Use invented names and `example.com` / `.org` / `.net`
  domains only. Edit `samples/generate_samples.py` and run `make samples`; don't hand-edit
  the generated `.eml` files.
- **Eval labels are written by hand** from the email text. If the mock cannot pass a case,
  mark it `xfail` with a reason rather than tuning labels to match the mock.
- **Never commit credentials.** Use `ant auth login` or export `ANTHROPIC_API_KEY` in your
  own shell. `.env` is git-ignored.

## Pull requests

Keep PRs focused. Make sure `make lint typecheck test eval` passes and paste the eval summary,
saying which mode (mock or Claude) produced it.
