"""A same-window observation may predate a decision by more than one tool batch."""

from __future__ import annotations

import json
import sys
from collections import Counter
from copy import deepcopy
from pathlib import Path

if not __package__:
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from test_cart_decision_link import _step
from test_cart_gap_coach import COMPLETE, prefix, together
from test_cart_recovery_assist import (
    CART,
    _receipt,
    _rows,
    _send,
    close_window,
    flow,
    page,
)
from test_cart_reply_guards import _page

REGRESS = ("serial", "parallel", "delayed", "precision")
OTHER = ("equal", "ordered", "other_id", "other_window", "unselected", "damaged", "concurrent")
_DATE = "2026-01-02T14:"
_LOOKUP = _DATE + "04:00Z"


def history(kind, omit):
    keys = {"other_id": [4, 5, 6], "unselected": [1, 2, 3]}.get(kind, [0, 1, 2])
    old = _page(*[_rows(i)[-1] for i in keys])
    clock = _DATE + {"equal": "03:00Z", "ordered": "02:01Z", "concurrent": "03:30Z"}.get(kind, "06:00Z")
    scope = {}
    if kind == "other_window":
        scope["start"] = _DATE + "00:01Z"
    if kind == "precision":
        scope.update(start=_DATE + "00:00.000Z", end=_DATE + "02:00.000Z")
    # _page has its own fixed execution clock. Replace the exact footer field,
    # never the equal end_time, and verify the wire value before running.
    args, body = close_window(*old, **scope)
    start = "- Query executed at: "
    body = body.replace(start + _DATE + "02:00Z", start + clock)
    assert body.count(start + clock + " (UTC)") == 1
    early = args, body
    current = close_window(*page(range(3)))
    messages = prefix(early, current)
    if kind == "serial":
        messages = prefix(early, close_window(*page(range(5, 8), include=COMPLETE)), current)
    if kind in ("parallel", "concurrent"):
        messages = together(early, current)
    if kind == "damaged":
        messages[1]["content"] = messages[1]["content"].replace("Showing all 3", "Showing all 1")
    if omit:
        fn = messages[0]["tool_calls"][0]["function"]
        args = json.loads(fn["arguments"])
        assert args.pop("exclude_filter") is None
        fn["arguments"] = json.dumps(args)
    if kind == "delayed":
        a, x, b, y = messages
        messages = [a, b, y, x]
    return messages


def assess(kind, omit):
    messages = history(kind, omit)
    before = deepcopy(messages)
    (draft,) = flow.cart_decision.preview(messages, budget=1).queries
    add = _step(draft, 0, _rows(0), clock=_LOOKUP)
    result = flow.cart_decision.link(messages, add, budget=1)
    assert messages == before
    return bool(result and result["recovered"])


def assist(kind, omit):
    messages = history(kind, omit)
    before = deepcopy(messages)
    calls = []

    def dispatch(batch):
        calls.append(deepcopy(batch))
        if len(calls) == 1:
            return _receipt(messages, batch, [CART], clock=_LOOKUP)
        return _send(messages, batch, mode="aligned", service="cartservice")

    result = flow.run(messages, budget=3, dispatch_batch=dispatch)
    assert messages[: len(before)] == before
    assert result.offered == sum(len(b["tool_calls"]) for b in calls)
    return result.state, result.offered


def replay():
    counts = Counter()
    for group, kinds in (("backward", REGRESS), ("control", OTHER)):
        for kind in kinds:
            for omit in (True, False):
                counts[group + "_links"] += int(assess(kind, omit))
                counts[group + "_cases"] += 1
                if kind == "delayed":
                    continue
                state, n = assist(kind, omit)
                counts[group + "_" + state] += 1
                counts[group + "_calls"] += n
    return dict(counts)


if __name__ == "__main__":
    print(json.dumps(replay(), sort_keys=True))
