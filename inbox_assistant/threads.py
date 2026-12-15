"""Group messages into conversations.

Two passes over a union-find structure:

1. **Headers**: a message joins every Message-ID it names in ``In-Reply-To`` or
   ``References`` (even ids we never saw, so two replies to a missing parent still join).
2. **Subject fallback**: messages whose normalised subject matches (``Re:``/``Fwd:``
   stripped) *and* that share a participant are merged. Both conditions are required so two
   unrelated "Invoice" emails from different senders stay separate.
"""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime

from .models import Email, Thread

_PREFIX = re.compile(r"^\s*((re|fw|fwd|aw|sv|antw)\s*(\[\d+\])?\s*:\s*)+", re.IGNORECASE)


def normalise_subject(subject: str) -> str:
    return " ".join(_PREFIX.sub("", subject).lower().split())


class _UnionFind:
    def __init__(self) -> None:
        self.parent: dict[str, str] = {}

    def find(self, x: str) -> str:
        self.parent.setdefault(x, x)
        root = x
        while self.parent[root] != root:
            root = self.parent[root]
        while self.parent[x] != root:  # path compression
            self.parent[x], x = root, self.parent[x]
        return root

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[max(ra, rb)] = min(ra, rb)


def _participants(e: Email) -> set[str]:
    return {a for a in [e.from_addr, *e.to, *e.cc] if a}


def _sort_key(e: Email) -> tuple[float, str]:
    if e.date is None:
        return (0.0, e.message_id)
    d = e.date if e.date.tzinfo else e.date.replace(tzinfo=UTC)
    return (d.timestamp(), e.message_id)


def group_threads(emails: list[Email], owner: str | None = None) -> list[Thread]:
    uf = _UnionFind()
    for e in emails:
        uf.find(e.message_id)
        for ref in [*e.references, *([e.in_reply_to] if e.in_reply_to else [])]:
            uf.union(e.message_id, ref)

    owner_l = (owner or "").lower()
    by_subject: dict[str, list[Email]] = {}
    for e in emails:
        key = normalise_subject(e.subject)
        if len(key) >= 4:
            by_subject.setdefault(key, []).append(e)
    for group in by_subject.values():
        for i, a in enumerate(group):
            for b in group[i + 1 :]:
                shared = (_participants(a) & _participants(b)) - {owner_l}
                if shared:
                    uf.union(a.message_id, b.message_id)

    buckets: dict[str, list[Email]] = {}
    for e in emails:
        buckets.setdefault(uf.find(e.message_id), []).append(e)

    threads: list[Thread] = []
    for members in buckets.values():
        members.sort(key=_sort_key)
        root = members[0]
        tid = "t-" + hashlib.sha1(root.message_id.encode("utf-8")).hexdigest()[:10]
        subject = _PREFIX.sub("", root.subject).strip() or "(no subject)"
        threads.append(Thread(thread_id=tid, subject=subject, messages=members))
    threads.sort(key=lambda t: _sort_key(t.latest), reverse=True)
    return threads


def thread_date(t: Thread) -> datetime | None:
    return t.latest.date
