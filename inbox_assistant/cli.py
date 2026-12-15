"""Command line interface: ``inbox-assistant triage|digest|draft|eval|web``.

There is no ``send`` command, and there never will be: see docs/design-decisions.md.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from .llm import ProviderError, make_client, mock_requested
from .mock import MOCK_BANNER
from .models import Category, InboxReport, Tone
from .outputs import render_digest_json, render_digest_markdown, write_drafts
from .parsing import InboxLoadError, load_inbox
from .triage import triage_inbox

EXIT_USAGE = 2


def _common(p: argparse.ArgumentParser) -> None:
    p.add_argument("path", help="folder of .eml files, an .mbox file, or a .json export")
    p.add_argument(
        "--mock", action="store_true", help="offline heuristics, no API calls (or AGENT_MOCK=1)"
    )
    p.add_argument("--owner", help="inbox owner address (default: most common recipient)")
    p.add_argument(
        "--tone",
        choices=[t.value for t in Tone],
        default=Tone.FRIENDLY.value,
        help="tone for reply drafts (default: friendly)",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="inbox-assistant",
        description="Triage an inbox and draft replies with Claude. It can never send email.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    triage = sub.add_parser("triage", help="print the prioritised inbox")
    _common(triage)
    triage.add_argument("--json", action="store_true", help="print JSON instead of a table")

    digest = sub.add_parser("digest", help="write the daily digest (Markdown + JSON)")
    _common(digest)
    digest.add_argument("--out", default="digest.md", help="Markdown path (default: digest.md)")
    digest.add_argument("--json-out", help="JSON path (default: --out with .json suffix)")
    digest.add_argument("--json", action="store_true", help="also print the JSON digest")

    draft = sub.add_parser("draft", help="write reply drafts as .eml files (never sent)")
    _common(draft)
    draft.add_argument("--out", default="drafts", help="output folder (default: drafts/)")
    draft.add_argument("--json", action="store_true", help="print written paths as JSON")

    ev = sub.add_parser("eval", help="run the labelled eval set and write reports/")
    ev.add_argument("--mock", action="store_true", help="use the offline heuristics")
    ev.add_argument("--cases", default="evals/cases.yaml")
    ev.add_argument("--out", default="reports")
    ev.add_argument("--json", action="store_true", help="print the JSON report")

    web = sub.add_parser("web", help="start the local web demo (needs the [web] extra)")
    web.add_argument("--mock", action="store_true", help="use the offline heuristics")
    web.add_argument("--host", default="127.0.0.1")
    web.add_argument("--port", type=int, default=8000)
    return parser


def _run_triage(args: argparse.Namespace) -> InboxReport:
    emails, owner_from_file = load_inbox(args.path)
    client = make_client(mock_requested(args.mock))
    return triage_inbox(emails, client, owner=args.owner or owner_from_file, tone=Tone(args.tone))


def _print_table(report: InboxReport) -> None:
    rows = report.ordered()
    print(f"{'P':<2} {'CATEGORY':<16} {'FROM':<28} SUMMARY")
    for t in rows:
        flag = "!" if t.category == Category.SUSPICIOUS else " "
        sender = (t.sender or t.sender_email)[:27]
        summary = t.summary if len(t.summary) <= 90 else t.summary[:87] + "..."
        print(f"{t.priority:<2} {flag}{t.category.label:<15} {sender:<28} {summary}")
        for task in t.tasks:
            due = f" (due {task.due})" if task.due else ""
            print(f"{'':<48}- task: {task.text[:70]}{due}")
        if t.draft:
            print(f"{'':<48}- draft reply ready ({t.draft.tone.value})")
        for action in t.guard_actions:
            print(f"{'':<48}- guard: {action[:90]}")
    drafts = sum(1 for t in rows if t.draft)
    tasks = sum(len(t.tasks) for t in rows)
    suspicious = sum(1 for t in rows if t.category == Category.SUSPICIOUS)
    print(
        f"\n{len(rows)} conversations · {tasks} tasks · {drafts} drafts · "
        f"{suspicious} suspicious · nothing was sent"
    )


def _banner(report: InboxReport, to_stderr: bool = False) -> None:
    if report.mode == "mock":
        print(f"*** {MOCK_BANNER} ***", file=sys.stderr if to_stderr else sys.stdout)


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "eval":
            from .evaluation import main_eval

            return main_eval(args)
        if args.command == "web":
            return _run_web(args)

        report = _run_triage(args)
        if args.command == "triage":
            if args.json:
                _banner(report, to_stderr=True)
                print(render_digest_json(report))
            else:
                _banner(report)
                _print_table(report)
        elif args.command == "digest":
            md_path = Path(args.out)
            json_path = Path(args.json_out) if args.json_out else md_path.with_suffix(".json")
            md_path.parent.mkdir(parents=True, exist_ok=True)
            json_path.parent.mkdir(parents=True, exist_ok=True)
            md_path.write_text(render_digest_markdown(report), encoding="utf-8")
            json_path.write_text(render_digest_json(report) + "\n", encoding="utf-8")
            _banner(report, to_stderr=args.json)
            if args.json:
                print(render_digest_json(report))
            else:
                print(f"Wrote {md_path} and {json_path}")
        elif args.command == "draft":
            paths = write_drafts(report, Path(args.out))
            _banner(report, to_stderr=args.json)
            if args.json:
                print(json.dumps({"drafts": [str(p) for p in paths], "sent": 0}, indent=2))
            else:
                for p in paths:
                    print(f"draft: {p}")
                print(
                    f"{len(paths)} draft(s) written to {args.out}/ (X-Draft: true). Nothing sent."
                )
        return 0
    except InboxLoadError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except ProviderError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE if exc.kind == "auth" else 1


def _run_web(args: argparse.Namespace) -> int:
    try:
        import uvicorn

        from .web.app import create_app
    except ImportError:
        print('error: the web demo needs the web extra: pip install -e ".[web]"', file=sys.stderr)
        return EXIT_USAGE
    app = create_app(mock=mock_requested(args.mock))
    uvicorn.run(app, host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
