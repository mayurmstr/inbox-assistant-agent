# Architecture

## Layout

```text
inbox_assistant/
  parsing.py      .eml folder / .mbox / .json -> Email (stdlib email, mailbox, html.parser)
  threads.py      Message-ID / In-Reply-To / References union-find + subject fallback
  safety.py       pre-model detectors (injection, hidden HTML, phishing) + post-model guards
  prompts.py      system prompt; email rendered inside <untrusted_email> blocks
  llm.py          ModelRequest/ModelResponse, AnthropicClient (the only network code)
  mock.py         MockClient: keyword heuristics + template drafts (NOT Claude)
  triage.py       pipeline: thread -> scan -> model -> validate (retry once) -> guard
  outputs.py      digest (Markdown + JSON) and .eml drafts with X-Draft: true
  evaluation.py   eval runner: deterministic checks, gate, JSON + Markdown report
  cli.py          triage | digest | draft | eval | web
  web/            FastAPI app + one static page (no build step, no CDN)
samples/          synthetic inbox (.eml, .mbox, .json) + generate_samples.py
evals/            cases.yaml (22 labelled cases) + extra/ adversarial emails
```

## Data flow for one conversation

```mermaid
flowchart LR
    src[".eml folder / .mbox / .json"] --> parse["parsing.py<br/>text, hidden HTML text,<br/>links, attachment names"]
    parse --> thr["threads.py<br/>group conversations"]
    thr --> scan["safety.scan_thread<br/>injection · hidden text · phishing"]
    scan --> prompt["prompts.py<br/>&lt;untrusted_email&gt; blocks<br/>+ pre-scan findings"]
    prompt --> client{{"ModelClient"}}
    client --> claude["AnthropicClient<br/>claude-opus-5-5<br/>structured output"]
    client --> mock["MockClient<br/>heuristics, labelled mock"]
    claude --> validate["pydantic TriageOutput<br/>check stop_reason, retry once"]
    mock --> validate
    validate --> guard["safety.apply_guards<br/>force suspicious · drop unsafe tasks<br/>discard leaking drafts"]
    guard --> out["digest.md / digest.json<br/>drafts/*.eml (X-Draft: true)<br/>web UI"]
```

Both clients receive the same `ModelRequest` and their output goes through the same
validation and guards, so the mock exercises the real code paths. The mock reads the parsed
thread from `request.metadata` (never sent to the API) instead of re-parsing the prompt.

## Trust boundaries

| Data | Trusted? | Where it goes |
|---|---|---|
| System prompt, schema, tone, owner address | yes (ours) | system prompt / request params |
| Pre-scan findings from `safety.py` | yes (computed by code) | user turn, outside the email blocks |
| Email headers, bodies, link text, attachment names | **no** | user turn, inside `<untrusted_email>` blocks; delimiter look-alikes are neutralised |
| Hidden HTML text | **no** | never shown to the model as content; only the detector's finding is |
| Model output | **no** | validated by pydantic, then guarded in code |

Draft recipients and threading headers (`To`, `In-Reply-To`, `References`) are set by code
from the original message. The model only writes the body.

## Real-mode request shape

`client.beta.messages.create(model="claude-opus-5-5", betas=["server-side-fallback-2026-07-01"],
fallbacks="default", system=[...cache_control...], messages=[user],
output_config={"format": {"type": "json_schema", "schema": TRIAGE_JSON_SCHEMA}, "effort": "medium"})`.
No `thinking`, sampling parameters or forced `tool_choice` (all rejected by this model). The
pipeline checks `stop_reason` before reading content: `refusal` becomes a visible "review
manually" result, `max_tokens` and schema-invalid output are retried once.
