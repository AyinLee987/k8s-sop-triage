"""Review a proposed Charge diagnosis against one ticket's visible observations only.

No clocks, answer keys, run directories or query callbacks enter the check.
Position zero is the initial observation. A submission follows the last receipt.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field

from .timing_pairs import HYPOTHESES, PAGES


@dataclass(frozen=True)
class Check:
    status: str
    remaining: int
    submitted_at: int
    excluded_at: int | None = None
    next_page: str | None = None
    # Kept out of the feedback channel. The driver can separately evaluate a
    # policy that adopts a unique explanation from public evidence.
    unique: str | None = field(default=None, repr=False)

    def hint(self):
        return {
            "status": self.status,
            "remaining": self.remaining,
            "submitted_at": self.submitted_at,
            "excluded_at": self.excluded_at,
            "next_page": self.next_page,
        }


def available(seen):
    """A difference of raw durations is available only after both sides were checked."""
    sides = tuple(k for k in ("client", "server") if k not in seen)
    return sides or (() if "residual" in seen else ("residual",))


def _suggest(paths, seen):
    # Prefer a page that distinguishes the most hypotheses immediately.
    # Then minimize worst remaining ambiguity. Stable ties prefer the client.
    def priority(page):
        groups = Counter(frozenset(HYPOTHESES[key].intersection(PAGES[page])) for key in paths)
        return -sum(n == 1 for n in groups.values()), max(groups.values())

    return min(available(seen), key=priority, default=None)


def review(ticket, receipts, draft):
    """Receipts are (ticket, page, fields) in arrival order. None means abstention."""
    if type(ticket) is not str or not re.fullmatch("[a-f0-9]{32}", ticket):
        raise ValueError("invalid ticket")
    if draft is not None and (type(draft) is not str or draft not in HYPOTHESES):
        raise ValueError("unknown diagnosis")
    if type(receipts) not in (tuple, list) or not 1 <= len(receipts) <= len(PAGES):
        raise ValueError("empty or excessive receipt sequence")
    seen = set()
    paths = list(HYPOTHESES)
    excluded = None
    incomplete = False
    for index, receipt in enumerate(receipts):
        if type(receipt) not in (tuple, list) or len(receipt) != 3:
            raise ValueError("invalid receipt")
        owner, page, values = receipt
        allowed = available(seen) if index else ("initial",)
        if type(owner) is not str or owner != ticket or type(page) is not str or page not in allowed:
            raise ValueError("mixed, repeated or out-of-order receipt")
        seen.add(page)
        if type(values) is not dict or set(values) != set(PAGES[page]):
            raise ValueError("unexpected observation fields")
        if any(type(v) is not str or v not in ("long", "short", "uncertain") for v in values.values()):
            raise ValueError("unexpected observation band")
        if "uncertain" in values.values():
            incomplete = True
            continue
        longs = {key for key, value in values.items() if value == "long"}
        paths = [name for name in paths if HYPOTHESES[name].intersection(values) == longs]
        if draft is not None and excluded is None and draft not in paths:
            excluded = index
    position = len(receipts)
    if incomplete or not paths:
        # Outside the experiment contract. Do not fault the draft when even the observations conflict.
        return Check("incomplete" if incomplete else "inconsistent", 0, position)
    unique = paths[0] if len(paths) == 1 else None
    if draft is None:
        status = "withheld" if unique else "unresolved"
    elif excluded is not None:
        status = "contradicted"
    else:
        status = "supported" if unique else "premature"
    page = None if unique else _suggest(paths, seen)
    return Check(status, len(paths), position, excluded, page, unique)
