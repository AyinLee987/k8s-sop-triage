"""Cumulative receipt checks after planning a single decision. Synthetic records only."""

import json
from copy import deepcopy

import pytest
from test_cart_decision import page
from test_cart_exclusion_retry import close_window
from test_cart_focus_group import _REASON
from test_cart_gap_coach import COMPLETE, together
from test_cart_rpc_review import example
from test_log_funnel import page as fixture_page
from test_visible_failures import STAMP

from experiments.business.cart_focus import _exchange
from triage import cart_decision as cd


def _rows(i, mode=None):
    error, done = example(_REASON, f"private-{i}")
    first = {**done, "message": "request started", "timestamp": STAMP + "040Z"}
    if mode == "conflict":
        error["session"] = "other"
    if mode == "duplicate":
        return error, error, done
    if mode == "missing":
        return first, done
    if mode == "late":
        first["timestamp"] = done["timestamp"]
    if mode == "reverse":
        return first, done, error
    return first, error, done


def _step(draft, index, rows, *, clock=None):
    n = len(rows)
    params, template = fixture_page(
        total=20,
        matched=n,
        available=n,
        excluded=0,
        include=draft.params["filter"],
        exclude=None,
        limit=draft.params["limit"],
        window=False,
    )
    text = "\n".join(
        [*(json.dumps(row, sort_keys=True, separators=(",", ":")) for row in rows), template.split("\n", n)[-1]]
    )
    if clock:
        params, text = close_window(params, text, clock=clock)
    return _exchange((params, text, ()), "next-" + str(index))


def _trial(n=3):
    history = together(page([0, 1, 2]), page([0, 1, 2], include=COMPLETE))
    plan = cd.preview(history, budget=n)
    actions = [_step(d, i, _rows(i)) for i, d in enumerate(plan.queries)]
    return history, actions


@pytest.mark.parametrize("arrival", ["serial", "parallel", "delayed"])
def test_every_verified_pair_is_credited_once_by_visibility_not_reply_order(arrival):
    history, [(a, x), (b, y), (c, z)] = _trial()
    extra = [a, x, b, y, c, z]
    turns = [2, 3, 4]
    visible = [3, 4, 5]
    if arrival == "parallel":
        extra = [
            {"role": "assistant", "tool_calls": a["tool_calls"] + b["tool_calls"] + c["tool_calls"]},
            z,
            x,
            y,
        ]
        turns = [2, 2, 2]
        visible = [3, 3, 3]
    if arrival == "delayed":
        extra = [a, b, y, c, x, z]
        visible = [5, 4, 5]
    snapshot = deepcopy((history, extra))
    result = cd.link(history, extra, budget=3)
    assert (history, extra) == snapshot and len(result["recovered"]) == 3
    assert not result["unresolved"] and not result["pending"] and not result["conflict"]
    assert "private" not in json.dumps(result) and "next-" not in json.dumps(result)
    for i, item in enumerate(result["recovered"]):
        assert item == {
            "issued": 1,
            "line": i + 1,
            "later": {
                "issued": 3 + i,
                "turn": turns[i],
                "visible_from": visible[i],
                "rpc": "shippingservice.GetQuote",
                "code": "Unavailable",
                "error_line": 2,
                "completion_line": 3,
            },
        }


@pytest.mark.parametrize(
    "mode,category",
    [
        ("conflict", "conflict"),
        ("duplicate", "conflict"),
        ("missing", "unresolved"),
        ("reverse", "unresolved"),
        ("late", "unresolved"),
    ],
)
def test_invalid_evidence_is_local_and_never_credited_as_a_second_target(mode, category):
    history, actions = _trial()
    plan = cd.preview(history, budget=3)
    earlier = cd.link(history, [], budget=3)
    assert len(earlier["pending"]) == 3
    extra = actions[0] + _step(plan.queries[1], 1, _rows(1, mode))
    result = cd.link(history, extra, budget=3)
    assert result[category] == [{"issued": 1, "line": 2}]
    assert result["pending"] == [{"issued": 1, "line": 3}]
    assert [r["line"] for r in result["recovered"]] == [1]


def test_overlapping_groups_and_a_late_contradiction_withdraw_only_one_result():
    history = together(page([0, 1, 0, 1, 0, 1]), page([0, 2, 0, 2, 0, 2]))
    a, b = cd.preview(history, budget=2).queries
    x = _step(a, 1, [*_rows(0), *_rows(1)])
    y = _step(b, 2, [*_rows(0, "conflict"), *_rows(2)])
    first = cd.link(history, x, budget=2)
    assert len(first["recovered"]) == 2 and len(first["pending"]) == 1
    final = cd.link(history, x + y, budget=2)
    assert final["conflict"] == [{"issued": 1, "line": 1}]
    assert [(r["issued"], r["line"]) for r in final["recovered"]] == [(1, 2), (2, 2)]


@pytest.mark.parametrize(
    "bad",
    [
        "repeat",
        "late_id",
        "over_budget",
        "swapped",
        "missing",
        "role",
        "body",
        "tamper",
        "duplicate_response",
        "foreign_tool",
    ],
)
def test_inconsistent_receipts_and_scope_never_export_a_partial_report(bad):
    history, actions = _trial()
    a, x, b, y = actions[0] + actions[1]
    extra = [a, x, b, y]
    if bad == "repeat":
        extra = [a, x, a, x]
    elif bad == "late_id":
        extra = [x, a, b, y]
    elif bad == "over_budget":
        extra += actions[2]
    elif bad == "swapped":
        extra = [b, y, a, x]
    elif bad == "missing":
        extra.pop()
    elif bad == "role":
        extra.append({"role": "assistant", "content": "done"})
    elif bad == "body":
        x["content"] = x["content"].replace("private-0", "private-other")
    elif bad == "tamper":
        b["tool_calls"][0]["function"]["arguments"] = "{}"
    elif bad == "duplicate_response":
        extra.append(y)
    elif bad == "foreign_tool":
        b["tool_calls"][0]["function"]["name"] = "other"
    assert cd.link(history, extra, budget=2) is None


@pytest.mark.parametrize(
    "clock,ok", [("14:01:00", False), ("14:02:59", False), ("14:03:00", True), ("14:04:00", True)]
)
def test_bounded_lookups_require_closed_window_and_no_backward_clock(clock, ok):
    history = together(close_window(*page([0, 1, 2])))
    (draft,) = cd.preview(history, budget=1).queries
    extra = _step(draft, 0, _rows(0), clock=f"2026-01-02T{clock}Z")
    result = cd.link(history, extra, budget=1)
    assert bool(result) == ok
    if ok:
        assert len(result["recovered"]) == 1


def test_visible_sibling_clock_is_binding_only_after_arrival():
    history = together(close_window(*page([0, 1, 2])))
    first, second = cd.preview(history, budget=2).queries
    a, x = _step(first, 0, _rows(0), clock="2026-01-02T14:04:00Z")
    b, y = _step(second, 1, _rows(1), clock="2026-01-02T14:03:30Z")
    assert cd.link(history, [a, x, b, y], budget=2) is None
    assert len(cd.link(history, [a, b, x, y], budget=2)["recovered"]) == 2
    initial = together(
        close_window(*page([0, 1, 2])),
        close_window(*page([0, 1, 2], include=COMPLETE), clock="2026-01-02T14:06:00Z"),
    )
    assert cd.link(initial, [a, x], budget=1) is None


def test_uncapped_page_remains_pending_without_disabling_sibling_queries():
    _, body = page([3], include=COMPLETE)
    params, template = fixture_page(
        total=3, matched=1, available=1, excluded=0, include=COMPLETE, exclude=None, limit=None, window=False
    )
    no_cap = (params, body.splitlines()[0] + "\n" + template.split("\n", 1)[1])
    history = together(page([0, 1, 2]), no_cap)
    plan = cd.preview(history, budget=2)
    assert plan.summary["targets"] == 4 and plan.summary["covered"] == 2
    assert [q.issued for q in plan.queries] == [1, 1]
    x, y = (_step(d, i, _rows(i)) for i, d in enumerate(plan.queries))
    result = cd.link(history, x + y, budget=2)
    assert len(result["recovered"]) == 2
    assert result["pending"] == [{"issued": 1, "line": 3}, {"issued": 2, "line": 1}]
