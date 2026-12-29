"""Negative controls and reference-meter checks for scope-conscious previews."""

from copy import deepcopy

import monitor_preview as p
import pytest
from test_monitor_log_scope import _case, _page
from test_monitor_population import _order


@pytest.mark.parametrize("cost,expected", [(4, {2, 3}), (3, {1}), (2, {1})])
def test_least_incremental_tokens_then_cardinality(cost, expected):
    assert p.minimal({1: cost, 2: 1, 3: 2}, lambda s: 1 in s or {2, 3} <= s) == expected


def test_tie_and_cap():
    assert p.minimal({7: 1, 3: 1}, bool) == {3}
    assert p.minimal({3: 12}, lambda _: True) == set()
    assert p.minimal(dict.fromkeys(range(11), 1), bool) == set(range(11))
    with pytest.raises(ValueError):
        p.minimal({1: 1}, lambda _: False)


def test_projected_conflict_keeps_the_original_immutable():
    prefix = _case([_page(), _page(200)])
    old = deepcopy(prefix)
    arrivals = p.m.tool_coach._arrivals(prefix, latest_only=False)
    _, req, reply = arrivals[1]
    fn = p.cart._page
    body = fn(req, reply, fill_log_default=True)[2]
    assert not p.project(arrivals, {})
    assert len(p.project(arrivals, {req["id"]: (body, "")})) == 1
    with pytest.raises(ValueError):
        p.project(arrivals, {req["id"]: ("changed original", "")})
    assert p.cart._page is fn and prefix == old
    assert not p.project(arrivals, {})


@pytest.mark.parametrize("reverse", [False, True])
def test_first_batch_does_not_restore_a_future_deficit(reverse):
    _, first = next(p.m.batches(_case([_order(1)])))
    batches = p.m.batches(
        _case([_order(1)], [_order(i) for i in range(2, 6)], reverse=reverse)
    )
    arrivals = p.m.tool_coach._arrivals(first, latest_only=False)
    _, req, reply = arrivals[0]
    params, _, text, _ = p.cart._page(req, reply, fill_log_default=True)
    # Exercise the post-admission interface with one withheld synthetic record.
    full = p.history.Reply(1, 2, 1, params["pod_name"], text, None)
    plans = {1: (full, "", 10)}
    prior = [frozenset(), frozenset()]
    output = []
    for at, prefix in batches:
        record = {"messages": prefix}
        inputs = (
            p.monitor_log_scope._summary(prefix),
            p.symptom_scope.monitor_bounds(record)[1],
            p.population_ranks.read(record),
        )
        arr = p.m.tool_coach._arrivals(prefix, latest_only=False)
        facts = p.m.witness._facts(arr)
        output.append(
            p.step(arr, plans, at, facts, inputs, p.bounds(facts, inputs), prior)
        )
    assert output == [
        [[1, 0, 0, 0], [[], 1], [[1], 0]],
        [[1, 0, 0, 0], [[1], 0], [[], 0]],
    ]


def test_two_policies_keep_different_guarantees():
    data = p.h.get(p.RESULT)
    out = p.summarize(data)
    assert out["guarded"]["totals"]["miss"] == 59
    assert out["details"]["totals"]["miss"] == 22
    assert out["guarded"]["first_changed"]["FL03-r2"] == [19, 22]
    assert out["details"]["first_changed"]["FL10-r2"] == [12, None]
    for mode, expected in zip(
        p.MODES, [(3266065, 322489), (1784914, 309610)], strict=True
    ):
        stats = out[mode]["totals"]
        assert (stats["bound_net"], stats["full_net"]) == expected
        assert stats["residual"] > 0 and not stats.get("new")
    d = data["FL03-r2"]
    next(row for row in d["events"] if row[0] == 19)[2][1][0].append(39)
    with pytest.raises(ValueError):
        p.summarize(data)
