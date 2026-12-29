"""Only union verified visible completion sets, preserving contradiction vetoes."""

from collections import Counter

import monitor_pair_cache as cache
import pytest
from test_cart_source_conflict import pair, start
from test_frontend_history import _reply
from test_frontend_preview import _filler
from test_monitor_log_scope import _case
from test_monitor_population import _order
from test_visible_failures import STAMP

from scripts import monitor_cache_score as scoring


def _views(*pages):
    arrivals = cache.p.m.tool_coach._arrivals(_case(list(pages)), latest_only=False)

    def load(mask):
        return cache.p.m.witness._facts(
            [entry for j, entry in enumerate(arrivals) if mask & (1 << j)]
        )

    def compute(active):
        return cache.enumerate_views(len(arrivals), load, lambda _: None, cache=active)

    direct, n, _ = compute(False)
    estimate, k, fallback = compute(True)
    assert direct == estimate
    return estimate, n, k, fallback


def test_overlapping_complete_records_cannot_be_added_as_counts():
    states, n, k, fallback = _views(_order(1), _order(1), _order(3))
    assert (n, k, fallback) == (8, 5, 0)
    assert len(states[3]) == 1 and len(states[5]) == 2


@pytest.mark.parametrize(
    "extra", [{"session": "other"}, {"http.resp.took_ms": 21}, {"other": "field"}]
)
def test_singleton_withdrawal_forces_exact_replay(extra):
    states, n, k, fallback = _views(_order(1), _order(1, **extra), _order(3))
    assert len(states[1]) == len(states[2]) == 1 and not states[3]
    assert n == k == 8 and fallback == 3


def test_not_just_id_category_and_time():
    entry = {"a": ("order_ok", 12, "serialized-row-1")}
    changed = {"a": ("order_ok", 12, "serialized-row-2")}
    assert not cache.safe_union(entry, entry, [changed])
    assert not cache.safe_union(entry, {}, [entry])
    assert not cache.safe_union({}, entry, [{}])
    assert not cache.safe_union(entry, entry, [{}])


def test_start_line_conflict_even_if_completion_set_agrees():
    error, done = pair("private-request")
    rows = _filler()
    rows[30] = start(done, timestamp=STAMP + "041000001Z")
    first, late = _reply(1, 2, error, done), _reply(2, 3, *rows)
    pages = [(first, first.body), (late, cache.p.history._split(late)[0])]

    def evidence(mask):
        return cache.p.history._evidence(
            pages, {i for i in (1, 2) if mask & (1 << (i - 1))}
        )

    assert evidence(0)[0] == evidence(3)[0] and evidence(0)[1] != evidence(3)[1]
    with pytest.raises(ValueError):
        cache.enumerate_views(2, lambda m: {}, evidence, cache=True)


@pytest.mark.parametrize("n", [0, 1, 2, 3, 7, 8])
def test_shared_reference_and_unique_nodes(n):
    for enabled in (False, True):
        calls = []

        def read(mask, calls=calls):
            calls.append(mask)
            return {}

        views, charged, extra = cache.enumerate_views(
            n, read, lambda m: (), cache=enabled
        )
        assert not extra and len(calls) == len(set(calls)) == charged
        assert len(views) == 1 + n + n * (n - 1) // 2 + int(n > 2)
        assert charged == (1 + n + int(n > 1) if enabled else len(views))


def test_straight_arithmetic_fails_even_when_alert_is_preserved():
    total = Counter()
    for data in scoring.cohort().values():
        total.update(scoring.interactions(data))
    assert total["pairs"] == 159 and total["sum_records_wrong"] == 7
    assert total["sum_wrong"] == 9 and total["max_wrong"] == 16
    assert total["sum_higher"] == 1 and total["sum_lower"] == 8
    assert total["both_miss"] == 5
    assert not total["sum_alert_wrong"] and not total["max_alert_wrong"]


def test_timing_ledger_accounts_for_all_archived_cases():
    data = scoring.h.get(scoring.DOC)
    assert scoring.h.digest(data) == scoring.DIGEST
    assert len(data["cases"]) == 42
    report = scoring.summary(data)
    assert report["totals"] == {
        "pages": 107,
        "replays": 326,
        "rebuilt": 175,
        "fallback": 0,
        "index": 73,
        "pairs": 159,
    }
    assert report["median_ms"] == [2603.3, 1533.2]
