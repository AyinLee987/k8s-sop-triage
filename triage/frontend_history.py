"""Check and repair an in-memory frontend preview plan at each decision boundary."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from hashlib import sha256

from triage import log_preview, visible_failures


@dataclass(frozen=True, repr=False)
class Reply:
    """An already validated visible frontend page. Keep the raw fields local."""

    call: int
    visible_from: int
    target: int | str
    pod: str
    body: str
    preview: log_preview.Page


def _split(reply):
    page = reply.preview
    body = reply.body
    if not (type(body) is str and body and type(page) is log_preview.Page):
        raise ValueError("invalid preview source")
    lines = body.splitlines(keepends=True)
    if (
        type(page.fingerprint) is not bytes
        or page.fingerprint != sha256(body.encode()).digest()
        or type(page.count) is not int
        or page.count != len(lines)
        or type(page.include_counts) is not bool
        or type(page.indexes) is not tuple
        or not page.indexes
        or any(type(i) is not int or not 0 <= i < page.count for i in page.indexes)
        or tuple(sorted(set(page.indexes))) != page.indexes
    ):
        raise ValueError("invalid preview selection")
    kept = set(page.indexes)
    shown = "".join(lines[i] for i in page.indexes)
    hidden = "".join(text for i, text in enumerate(lines) if i not in kept)
    # Include malformed duplicates that can veto a match without supplying a valid event.
    facts, conflicts = {}, set()
    visible_failures._collect(hidden, reply.pod, reply.target, {}, facts, conflicts, check_start=True)
    return shown, conflicts | {req for req, _ in facts}


def _evidence(pages, restored):
    """Other pages can veto identity or timing. A positive pair still needs one shared page."""
    identities, facts, conflicts = {}, {}, set()
    collected = {}
    for reply, shown in pages:
        body = reply.body if restored is None or reply.call in restored else shown
        collected[reply.call] = visible_failures._collect(
            body, reply.pod, (reply.target, reply.pod), identities, facts, conflicts, check_start=True
        )
    errors, pairs = set(), set()
    for call, page in collected.items():
        by_line = {kinds["request complete"]: req for req, kinds in page.items() if "request complete" in kinds}
        for item in visible_failures._observations(page, facts, conflicts):
            if item.status >= 500:
                key = (call, by_line[item.completion_line])
                errors.add(key)
                if item.error_line is not None:
                    pairs.add(key)
    return errors, pairs


def _repair(pages, missing, restored, expected, actual):
    # Expanding an unrelated row on the same restored page can change another identity.
    # Re-check until equal. Each pass must restore at least one new page.
    while actual != expected:
        delta = (actual[0] ^ expected[0]) | (actual[1] ^ expected[1])
        restore = {call for _, req in delta for call in missing.get(req, ())} - restored
        if not restore:
            raise ValueError("cannot recover original evidence")
        restored.update(restore)
        actual = _evidence(pages, restored)


def inspect(replies, turns: int) -> list[dict]:
    """Return pre-repair drift and exact full-page restore instructions. Disclose only counters and positions."""
    if type(turns) is not int or turns < 1:
        raise ValueError("invalid turn count")
    batches, seen = defaultdict(list), set()
    for reply in replies:
        if (
            type(reply) is not Reply
            or type(reply.call) is not int
            or reply.call < 1
            or reply.call in seen
            or type(reply.visible_from) is not int
            or not 2 <= reply.visible_from <= turns
            or type(reply.pod) is not str
            or not reply.pod.strip()
            or not (
                (type(reply.target) is str and reply.target.strip())
                or (type(reply.target) is int and reply.target >= 1)
            )
        ):
            raise ValueError("invalid reply coordinates")
        seen.add(reply.call)
        batches[reply.visible_from].append(reply)

    rows, pages = [], []
    missing, restored = defaultdict(set), set()
    errors, pairs, shown_errors, shown_pairs = set(), set(), set(), set()
    for turn in range(1, turns + 1):
        prior = restored.copy()
        if turn in batches:
            for reply in sorted(batches[turn], key=lambda r: r.call):
                shown, hidden = _split(reply)
                pages.append((reply, shown))
                for req in hidden:
                    missing[req].add(reply.call)
            errors, pairs = _evidence(pages, None)
            shown_errors, shown_pairs = _evidence(pages, set())
            current = _evidence(pages, restored) if restored else (shown_errors, shown_pairs)
            _repair(pages, missing, restored, (errors, pairs), current)
        rows.append(
            {
                "turn": turn,
                "pages": len(pages),
                "errors": len(errors),
                "pairs": len(pairs),
                "added_errors": len(shown_errors - errors),
                "lost_errors": len(errors - shown_errors),
                "added_pairs": len(shown_pairs - pairs),
                "lost_pairs": len(pairs - shown_pairs),
                "restore": sorted(restored - prior),
                "restored": sorted(restored),
            }
        )
    return rows
