# Design decisions

## 1. No sending, by construction

The assistant has no SMTP, IMAP, POP, Graph or Gmail code, and the package imports no
networking library except the `anthropic` SDK (in `llm.py` only). There is no `send` command,
API route or button. This is enforced by `tests/test_no_send.py`, which scans every module's
imports and calls, checks the CLI's sub-commands and the web routes, and runs the full mock
pipeline with sockets disabled.

Why: an email agent that *can* send is one prompt injection away from exfiltrating the inbox.
Taking the capability away is a stronger guarantee than any instruction to the model. Drafts
are `.eml` files with `X-Draft: true` and a "NOT SENT" banner; a human opens, edits and sends
them from their own mail client.

## 2. Defence in depth for prompt injection

1. **Separation**: email content only ever appears in the user turn inside
   `<untrusted_email>` blocks. Delimiter look-alikes inside emails are replaced.
2. **Instruction**: the system prompt says the blocks are third-party data and lists common
   attack shapes.
3. **Detection in code**: `safety.scan_email` looks for injection phrases, fake role markers,
   bulk-forwarding requests, orders addressed to an AI, delimiter spoofing and hidden HTML
   text with instructions. Findings are passed to the model *outside* the data blocks.
4. **Guards in code**: whatever the model returns, `apply_guards` forces `suspicious`, strips
   tasks and drafts, removes dangerous tasks (bulk forwarding, credentials, gift cards, bank
   detail changes, transfers to new accounts) and discards drafts that leak another
   conversation's text, identifiers, amounts, addresses or correspondents.

Tests simulate a model that *obeys* every injection (`tests/test_triage.py`) and check that the
final output is still safe.

## 3. Phishing needs two independent signals

One weak signal (a single "verify your password", or an unusual Reply-To) is shown as a
warning but does not condemn the email; two different kinds (credential request, pressure,
link text/target mismatch, payment redirection, Reply-To mismatch) do. This keeps the false
positive rate at zero on the benign eval cases. Injection signals alone are enough.

## 4. Benign hidden HTML is allowed

Newsletters routinely hide a "preheader" line. Hidden text is only a signal when it contains
instructions (injection patterns or credential requests). The sample newsletter has a benign
preheader to keep this honest.

## 5. Triage per conversation, from the latest inbound message

A thread is triaged as a whole (the model sees every message), and the mock bases category,
tasks and draft on the latest message *not* from the owner. If the owner replied last, the
thread is FYI ("waiting on them").

## 6. The mock is a product, not a stub

It produces the same schema with keyword heuristics, regex date parsing (ISO, "December 31,
2026", "22 December", "by Friday", "within 10 days"), phishing signals and tone-aware
template drafts with `[add answer]` placeholders. It never invents facts. Every mock result is
labelled `source: "mock"` and shown with a banner.

## 7. Hand-written schema for structured output

`TRIAGE_JSON_SCHEMA` is written by hand (enum for priority, nullable via `anyOf`) to stay
within structured-output limits, and a test keeps it in sync with the pydantic model. Pydantic
still validates everything, with one retry on invalid output.
