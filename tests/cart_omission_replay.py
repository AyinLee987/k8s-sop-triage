"""Synthetic ablation of an omitted log exclusion at the live recovery boundary."""

from __future__ import annotations

import json
import sys
from collections import Counter
from copy import deepcopy
from itertools import product
from pathlib import Path

if not __package__:
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from test_cart_gap_coach import prefix, together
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

POSITIONS = ("before", "parallel", "reversed")
KINDS = (
    "success",
    "identity",
    "duplicate",
    "independent",
    "footer",
    "echo",
    "other_pod",
    "other_id_pod",
    "partial",
)


def scenario(position, kind, omit):
    rows = []
    for i in range(3):
        done = _rows(i + 3 if kind in ("independent", "other_id_pod") else i)[-1]
        if kind == "identity":
            done["session"] = "another"
        if kind in ("success", "footer", "echo", "other_id_pod") or (kind == "partial" and i == 2):
            done["http.resp.status"] = 200
        rows.append(done)
    older = close_window(*_page(*rows))
    current = close_window(*page(range(3)))
    if kind in ("other_pod", "other_id_pod"):
        params, body = older
        pod = params["pod_name"]
        older = ({**params, "pod_name": "frontend-second"}, body.replace(pod, "frontend-second"))
    history = (prefix if position == "before" else together)(older, current)
    msg = history[0]["tool_calls"][0]["function"]
    if omit:
        params = json.loads(msg["arguments"])
        assert params.pop("exclude_filter") is None
        msg["arguments"] = json.dumps(params)
    peer = history[1]
    if kind == "footer":
        peer["content"] = peer["content"].replace("Showing all 3", "Showing all 1")
    if kind == "echo":
        peer["content"] = peer["content"].replace('"exclude_filter": null', '"exclude_filter": "test"', 1)
    if position == "reversed":
        history[1:] = history[:0:-1]
    return history


def trial(position, kind, omit):
    history = scenario(position, kind, omit)
    before = deepcopy(history)
    batches = []

    def dispatch(batch):
        batches.append(deepcopy(batch))
        if len(batches) == 1:
            return _receipt(history, batch, [CART])
        return _send(history, batch, mode="aligned", service="cartservice")

    result = flow.run(history, budget=3, dispatch_batch=dispatch)
    assert history[: len(before)] == before
    assert result.offered == sum(len(b["tool_calls"]) for b in batches)
    assert result.state in (("invalid",) if kind == "echo" else ("idle", "checked"))
    return (result.state, result.offered, (result.counts or {}).get("pending", 0))


def replay():
    totals = Counter()
    for position, kind in product(POSITIONS, KINDS):
        normal, omitted = (trial(position, kind, omit) for omit in (False, True))
        group = (
            "contradiction"
            if kind in ("success", "identity", "other_pod")
            else "partial"
            if kind == "partial"
            else "control"
        )
        totals[group + "_pairs"] += 1
        totals[group + "_differences"] += int(normal != omitted)
        totals[group + "_explicit_calls"] += normal[1]
        totals[group + "_omitted_calls"] += omitted[1]
    return dict(totals)


if __name__ == "__main__":
    print(json.dumps(replay(), sort_keys=True))
