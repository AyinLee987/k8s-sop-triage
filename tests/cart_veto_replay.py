"""Replay non-citable peers at the pre-completion decision, cart index, monitor and report."""

from __future__ import annotations

import json
import sys
from collections import Counter
from copy import deepcopy
from itertools import product
from pathlib import Path

if not __package__:
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from test_cart_request_veto import _DONE, _OTHER, _OUTSIDE, CODE, REQ, _page
from test_log_claim import _answer
from test_log_first import _start

from triage import cart_request_review, log_claim, monitor_log_scope, tool_coach


def _trial(reason, kind, position, reverse):
    bad = {
        "outside": _OUTSIDE,
        "pod": {**_OTHER, "pod": "different"},
        "container": {**_OTHER, "container": "worker"},
    }[reason]
    contrary = {**_DONE, CODE: 200}
    compare = {
        "conflict": contrary,
        "duplicate": _DONE,
        "other": {**contrary, REQ: "unrelated"},
        "invalid": contrary,
        "multic": contrary,
        "new": {**_DONE, REQ: "private-new"},
    }
    params, body = _page(compare[kind], bad, multi=kind == "multic")
    if kind == "invalid":
        body = body.replace("Showing all 2", "Showing all 3")
    rows = [({**params, "limit": 6}, body)]
    rows.insert(position - 1, _page(_DONE))
    actor, prefix, _ = _start(rows, position, reverse)
    before = deepcopy(prefix)
    receipt = actor.completed_log_evidence(prefix, compacted=False)
    assert receipt["source"] == position and receipt["receipt"]["state"] == "nonempty"
    claim = log_claim.review([*prefix, _answer(rows)[-1]], source=position)
    sources = list(monitor_log_scope._sources(tool_coach._arrivals(prefix)))
    index = cart_request_review.review(prefix)
    assert prefix == before and index["verified_frontend_pages"] == 1
    cited = bool(receipt["witnesses"])
    assert cited == bool(claim) == bool(sources) == bool(index["requests"])
    if cited:
        witness = {"turn": 1, "issued": position, "completion_line": 1}
        assert claim["witness"] == receipt["witnesses"]["http_500"] == witness
        assert sources == [{"turn": 1, "issued": position, "first_line": 1, "distinct": 1}]
        assert index["distinct_requests"] == 1
    return cited


def run():
    stats = Counter()
    for reason, kind, position, reverse in product(
        ("outside", "pod", "container"),
        ("conflict", "duplicate", "other", "invalid", "multic", "new"),
        (1, 2),
        (False, True),
    ):
        cited = _trial(reason, kind, position, reverse)
        stats[kind] += 1
        stats[kind + "_cited"] += int(cited)
    return stats


if __name__ == "__main__":
    print(json.dumps(run(), sort_keys=True))
