"""Policy isolation, asynchronous pages, and evidence integrity in the masking audit."""

from copy import deepcopy

import monitor_masking as m
import pytest
from test_monitor_log_scope import _case, _page


def row(i, matched=10, **kw):
    values = {
        "case": "a",
        "visible": 2,
        "service": "frontend",
        "lookback_s": 60,
        "clock": 42,
        "total": 30,
        "shown": 2,
        "multiple": 0,
        "include": 1,
        "exclude": 1,
        "call": i,
        "matched": matched,
        "excluded": 0,
        "time_removed": 0,
        "available": matched,
    }
    values.update(kw)
    return values


@pytest.mark.parametrize(
    "change",
    [
        {"case": "b"},
        {"service": "other"},
        {"visible": 3},
        {"lookback_s": 0},
        {"clock": 0},
        {"clock": 43},
        {"lookback_s": 30},
    ],
)
def test_other_scope_kept(change):
    assert all(not m.choose([row(1), row(2, 12, **change)], a) for a in m.ARMS)


def test_ties_are_not_broken_by_reply_order():
    group = [row(3, 15), row(1, 15), row(2)]
    assert m.choose(group, "largest") == m.choose(group[::-1], "largest") == {2}
    assert m.choose(group, "first") == {2, 3}
    assert m.choose(group, "last") == {1, 2}
    assert m.choose(group, "similar") == {2}
    assert m.choose(group, "counts") == set()


@pytest.mark.parametrize("k", m.EXTRA)
def test_one_more_metadata_difference_keeps_smaller(k):
    group = [row(1), row(2, 15, **{k: row(1)[k] + 1})]
    assert m.choose(group, "largest") == {1}
    assert not m.choose(group, "similar")


@pytest.mark.parametrize("reverse", [True, False])
def test_conflict_can_resurrect_evidence(reverse):
    history = _case([_page(), _page(200)], reverse=reverse)
    history[1]["content"] = "private author comments"
    before = deepcopy(history)
    [(at, p)] = m.batches(history)
    assert at == 2 and "private author comments" not in repr(p)
    actual, orig = m.view(p, at, set())
    bound, kept = m.view(p, at, {2})
    assert (actual, bound, m.delta(orig, kept), m.delta(kept, orig)) == (0, 1, 0, 1)
    assert history == before
    with pytest.raises(ValueError):
        m.view(p, at, {3})
    with pytest.raises(ValueError):
        list(m.batches(history[:-1]))


def test_batch_no_lookahead():
    def first():
        yield from _case([_page()])
        raise AssertionError("future accessed")

    assert next(m.batches(first()))[0] == 2


def test_withdrawal_and_repair():
    data = m.h.get(m.RESULT)
    r = m.summarize(data)
    assert (r["eligible"], r["turns"], r["alerts"]) == (336, 451, 130)
    rows = data["FL03-r2"]["changes"]
    assert [19, [30, 32], 0, 39, 0, [[3, 0, 0], [0, 39, 0]]] in rows
    assert r["arms"]["largest"]["delayed"] == {"FL03-r2": [19, 22]}
    assert r["arms"]["first"]["weaker"] == {"FL07-r1": 15}
    assert not any(s["added"] for s in r["arms"].values())
    assert not r["arms"]["counts"]["pages"]
    rows[0][1] = [32]
    with pytest.raises(ValueError):
        m.summarize(data)
