"""One optional archive recheck for the synthetic HTTP evidence protocol.

Never issue the original purchase. The reader supplies a full projection
of the same batch. A disagreement blocks the batch, including apparently
unrelated answers. Per-task details stay in http_partial for debugging.
"""

from __future__ import annotations

from collections import Counter
from copy import deepcopy
from dataclasses import dataclass

from triage import http_check, http_partial
from triage.http_links import Hop

_ORDER = ("spans", "frontend", "receipts")


@dataclass(frozen=True)
class Evidence:
    client: Hop
    server: tuple[Hop, ...]
    failure: str | None


@dataclass(frozen=True)
class Decision:
    state: str
    # No actionable observations leave a partial or held batch.
    observations: tuple[tuple[Evidence, ...], ...]
    next_source: str | None
    read: str | None = None
    # One-based positions in the original manifest, including unresolved slots.
    gaps: tuple[tuple[int, str], ...] = ()


def _stop(source=None):
    return Decision("hold", (), None, source)


def _assess(tasks, pages, read=None):
    try:
        findings = http_partial.review(tasks, **pages)
        if any(row.state not in ("consistent", "gap") for row in findings):
            return _stop(read)
        missing = Counter(row.recheck for row in findings if row.state == "gap")
        if not missing:
            http_check.verify(tasks, **pages)
    except ValueError:
        return _stop(read)
    gaps = tuple((i, f.recheck) for i, f in enumerate(findings, 1) if f.state == "gap")
    # A whole source page costs one lookup. Prefer the source that can
    # resolve the most tasks; break ties in fixed order. Do not loop.
    if not missing:
        answers = tuple(
            tuple(Evidence(step.client, step.server, step.failure) for step in f.requests) for f in findings
        )
        return Decision("aligned", answers, None, read)
    choice = max(_ORDER, key=lambda key: missing[key]) if read is None else None
    return Decision("partial", (), choice, read, gaps)


def _extends(source, old, new):
    # Both projections have already passed schema and digest validation.
    # Never accept replacement or removal of existing evidence. Log or
    # span delivery order may change, but receipt order is significant.
    if source == "receipts":
        for a, b in zip(old, new, strict=True):
            for before, after in zip(a, b, strict=True):
                remaining = iter(after)
                if any(key not in remaining for key in before):
                    return False
        return True
    if source == "frontend":
        return Counter(old) <= Counter(new)

    def counts(rows):
        return Counter(tuple(sorted(r.items())) for r in rows)

    return counts(old) <= counts(new)


def investigate(tasks, spans, receipts, frontend, *, reread=None):
    """Return only protocol-level HTTP observations, never a write verdict.

    The caller supplies an immutable trusted manifest and, optionally, a
    read-only function accepting a source name. Missing, unavailable or
    unchanged archives consume the one lookup and cannot complete a batch.
    """
    pages = {"spans": spans, "receipts": receipts, "frontend": frontend}
    before = _assess(tasks, pages)
    name = before.next_source
    if name is None or reread is None:
        return before
    # Freeze the bounded, validated evidence before calling the reader.
    tasks, pages = deepcopy((tasks, pages))
    try:
        new = reread(name)
    except OSError:
        new = None
    if new is None:
        return Decision("partial", (), None, name, before.gaps)
    after = _assess(tasks, pages | {name: new}, name)
    if after.state == "hold" or not _extends(name, pages[name], new):
        return _stop(name)
    return after
