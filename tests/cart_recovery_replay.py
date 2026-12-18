"""Exercise the host callback against independent initial slots and fresh receipts."""

from __future__ import annotations

import json
import sys
from collections import Counter
from itertools import product
from pathlib import Path

if not __package__:
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from test_cart_recovery_assist import _ROUTES, CART, CONVERT, QUOTE, _trial


def run():
    counts = Counter()
    for reason, mode, order in product(
        _ROUTES,
        ("aligned", "selector", "unknown_ready", "service_target", "slice_port"),
        product([True, False], repeat=2),
    ):
        result, calls, h = _trial([reason], mode=mode, reverse=order[0], records=order[1])
        assert result.state == "checked" and result.service == _ROUTES[reason]
        assert result.offered == 3 and result.counts["pending"] == 2
        assert len(result.evidence) == 1 and result.evidence[0].original_call == 1
        summary = result.check.summary
        assert summary["need"] == {
            "unknown_ready": "review_members",
            "service_target": "review_mapping",
            "slice_port": "review_difference",
        }.get(mode, "matched")
        assert summary["selector"] == ("different" if mode == "selector" else "matches")
        assert len(calls) == 2 and len(h) == 7
        counts.update(checked=1, offered=result.offered, **{mode: 1})
    for cases, expected in [
        ([QUOTE, CART], "ambiguous"),
        ([CART, CONVERT], "ambiguous"),
        (["missing"], "unresolved"),
        ([QUOTE, "missing"], "partial"),
        (["conflict"], "conflict"),
        (["duplicate"], "conflict"),
        ([CART, "conflict"], "conflict"),
    ]:
        result, calls, _ = _trial(cases)
        assert result.state == expected and not result.service and result.offered == 1 and len(calls) == 1
        counts.update(held=1, offered=1, **{expected: 1})
    return counts


if __name__ == "__main__":
    print(json.dumps(run(), sort_keys=True))
