"""Compare disjoint paired Charge sessions after verifying every shared draft and reply."""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from pathlib import Path

from . import timing_coach as coach
from . import timing_drafts as drafts
from . import timing_pairs as pairs
from . import timing_session as session


def _files(run, path):
    session._roots(run, path)
    if not path.is_dir():
        raise ValueError("missing attempts")
    names = set()
    for p in path.iterdir():
        if not re.fullmatch("[a-f0-9]{32}[.]jsonl", p.name) or p.is_symlink() or not p.is_file():
            raise ValueError("unexpected attempt")
        names.add(p.stem)
    return names


def _index(run, batches):
    by_ticket = {}
    for i, batch in enumerate(batches, 1):
        if batch.is_symlink() or not batch.is_dir():
            raise ValueError("invalid batch")
        control = _files(run, batch / "control")
        if not control or control != _files(run, batch / "hint"):
            raise ValueError("unpaired batch")
        if control.intersection(by_ticket):
            raise ValueError("repeated ticket")
        by_ticket.update({key: i for key in control})
    if not by_ticket:
        raise ValueError("need at least one paired batch")
    return by_ticket


def _prefix(s):
    return s.receipts[: s.draft[1].submitted_at], s.draft[0]


def _summary(s, target):
    before, after = s.draft, s.final
    prior = pairs.outcome(before[0], target)
    current = pairs.outcome(after[0], target)
    already_unique = [
        i for i in range(1, len(s.receipts)) if coach.review(s.ticket, s.receipts[:i], None).unique is not None
    ]
    return Counter(
        n=1,
        queries=len(s.receipts) - 1,
        extra=len(s.receipts) - before[1].submitted_at,
        prior_exact=int(prior == "exact"),
        prior_abstained=int(prior == "abstained"),
        prior_partial=int(prior == "partial"),
        prior_wrong=int(prior == "wrong"),
        exact=int(current == "exact"),
        partial=int(current == "partial"),
        abstained=int(current == "abstained"),
        wrong=int(current == "wrong"),
        supported_exact=int(current == "exact" and after[1].status == "supported"),
        gained=int(prior != "exact" and current == "exact"),
        lost=int(prior == "exact" and current != "exact"),
        after_unique=len(already_unique),
        before_draft_after_unique=sum(i < before[1].submitted_at for i in already_unique),
    )


def _contrast(a, b, target):
    stop = a.draft[1].submitted_at
    page = a.draft[1].next_page if stop <= a.limit else None
    a_hit = a.final[0] == target
    b_hit = b.final[0] == target
    return Counter(
        identical_queries=int(a.receipts == b.receipts),
        identical_answer=int(a.final[0] == b.final[0]),
        both=int(a_hit and b_hit),
        neither=int(not a_hit and not b_hit),
        control_only=int(a_hit and not b_hit),
        hint_only=int(b_hit and not a_hit),
        suggestion_available=int(page is not None),
        control_matches=int(page is not None and len(a.receipts) > stop and a.receipts[stop][1] == page),
        hint_matches=int(page is not None and len(b.receipts) > stop and b.receipts[stop][1] == page),
    )


def compare(run, batches, *, limit=3):
    if type(limit) is not int or not 0 <= limit <= 3:
        raise ValueError("invalid budget")
    by_ticket = _index(run, batches)

    def load(ticket, initial, query):
        if ticket not in by_ticket:
            return None
        task = {k: initial if k == "initial" else query(k) for k in pairs.PAGES}
        batch = batches[by_ticket[ticket] - 1]
        a, b = (
            session.replay(ticket, task, batch / mode / (ticket + ".jsonl"), advice=mode == "hint", limit=limit)
            for mode in ("control", "hint")
        )
        if _prefix(a) != _prefix(b):
            raise ValueError("different receipts or proposal before review")
        return a, b

    sessions, summary, targets = drafts.freeze(run, load)
    if set(by_ticket) != set(sessions):
        raise ValueError("need each ticket exactly once")
    groups = {}
    for key, (a, b) in sessions.items():
        target = targets[key]
        results = {
            "control": _summary(a, target),
            "hint": _summary(b, target),
            "contrast": _contrast(a, b, target),
        }
        for name in ("all", str(by_ticket[key])):
            group = groups.setdefault(name, {k: Counter() for k in results})
            for kind, data in results.items():
                group[kind].update(data)
    return {"session": session.VERSION, "limit": limit, "source": summary, "groups": groups}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("batches", type=Path, nargs="+")
    parser.add_argument("--limit", type=int, default=3)
    args = parser.parse_args()
    print(json.dumps(compare(args.run, args.batches, limit=args.limit), indent=2))
