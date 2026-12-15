"""Independent order-statistic witnesses. Synthetic requests only."""

import json
from collections import Counter, defaultdict
from itertools import combinations_with_replacement, product
from statistics import median

import pytest

from triage import population_ranks as ranks
from triage.remediate import describe
from triage.symptom_scope import MARKER


def record(n, s, k, percentiles, checkout=None, failed=0):
    p50, p90, p99 = percentiles
    text = describe(
        {
            "seconds": 60,
            "requests": n,
            "slow_180ms": s,
            "share_slow": round(s / n, 3),
            "p50_ms": p50,
            "p90_ms": p90,
            "p99_ms": p99,
            "checkout_p50_ms": checkout,
            "checkout_attempts": k,
            "checkout_failed": failed,
            "http_500": 0,
        },
        checkout=True,
    )
    return {"messages": [{"role": "user", "content": MARKER + text}]}


def summarize(population, historical):
    times = sorted(t for _, t in population)
    orders = sorted(t for checkout, t in population if checkout)
    n, k = len(times), len(orders)
    percentiles = tuple(round(times[int(n * q)]) for q in (0.50, 0.90, 0.99))
    center = None
    if orders:
        center = round(orders[k // 2]) if historical else median(orders)
    return n, sum(t >= 180 for t in times), k, percentiles, center


def test_disjoint_gaps_exceed_each_single_tail_but_not_the_total():
    # At most 50 positions below 10, and 8 positions strictly between 20 and 30.
    summary = ranks.read(record(100, 0, 0, (10, 20, 30)))
    rows = [(False, 5)] * 52 + [(False, 25)] * 10
    result = ranks.bound(summary, reversed(rows))
    assert result["unmatched_min"] == result["all_min"] == 4
    assert result["witness"]["excess"] == 2
    assert "至少 4 条" in ranks.markdown(result)


def test_witness_uses_the_actual_zero_based_index_and_rounding():
    summary = ranks.read(record(479, 14, 0, (10, 100, 430)))
    result = ranks.bound(summary, [(False, 430.51)] * 5 + [(False, 430.5)])
    assert result["witness"] == {
        "group": "all",
        "percentile": 99,
        "total": 479,
        "rounded_ms": 430,
        "side": "above",
        "observed": 5,
        "capacity": 4,
        "excess": 1,
    }
    assert result["unmatched_min"] == 1
    text = ranks.markdown(result)
    assert "第 475 项" in text and "大于 430 毫秒的最多 4 次" in text


def test_checkout_witness_is_independent_of_a_global_tail():
    summary = ranks.read(record(479, 30, 25, (10, 70, 430), 233))
    result = ranks.bound(summary, [(True, 232)] * 24)
    assert result["witness"] == {
        "group": "checkout",
        "percentile": 50,
        "total": 25,
        "rounded_ms": 233,
        "side": "below",
        "observed": 24,
        "capacity": 12,
        "excess": 12,
    }
    assert result["all_min"] == 0 and result["unmatched_min"] == 12
    assert "小于 233 毫秒的最多 12 次" in ranks.markdown(result)


def test_even_median_keeps_the_larger_upper_tail_but_checks_the_complement():
    summary = ranks.read(record(2, 1, 2, (210, 210, 210), 110))
    result = ranks.bound(summary, [(True, 10), (True, 210)])
    assert result["unmatched_min"] == 0 and result["witness"] is None
    assert ranks.bound(summary, [(True, 0)])["unmatched_min"] == 1

    summary = ranks.read(record(100, 0, 2, (50, 100, 170), 50.5))
    for durations, minimum in [([10, 90], 1), ([10, 91], 0), ([10, 90, 91], 1)]:
        result = ranks.bound(summary, [(True, t) for t in durations])
        assert result["unmatched_min"] == minimum


def test_hidden_checkout_still_needs_the_only_long_enough_position():
    summary = ranks.read(record(4, 0, 1, (10, 50, 50), 50))
    result = ranks.bound(summary, [(False, 50)])
    assert result["all_min"] == result["checkout_min"] == result["other_min"] == 0
    assert result["unmatched_min"] == 1
    assert ranks.bound(summary, [(True, 50)])["unmatched_min"] == 0


def test_ties_to_even_do_not_merge_fast_and_slow_responses():
    summary = ranks.read(record(2, 1, 0, (180, 180, 180)))
    assert ranks.bound(summary, [(False, 179.5), (False, 180.5)])["unmatched_min"] == 0
    assert ranks.bound(summary, [(False, 179.5), (False, 179.99)])["unmatched_min"] == 1
    odd = ranks.read(record(1, 0, 0, (11, 11, 11)))
    for value in (10.5, 11.5):
        assert ranks.bound(odd, [(False, value)])["unmatched_min"] == 1


@pytest.mark.parametrize("historical", [True, False])
def test_both_checkout_medians_keep_every_actual_small_population(historical):
    types = list(product((True, False), (0, 10.5, 11.5, 179.75, 180, 180.5, 181.5, 300)))
    # Include all pairs for the arithmetic-mean case and odd/even rank ties.
    for n in range(1, 4):
        for rows in combinations_with_replacement(types, n):
            summary = ranks.read(record(*summarize(rows, historical)))
            result = ranks.bound(summary, rows)
            assert result is not None and result["unmatched_min"] == 0, rows
            assert result["witness"] is None


def test_order_and_route_counts_against_all_small_discrete_witnesses():
    # For odd checkout counts, the rounded upper median includes the
    # ordinary median. Every relevant rounded class and side of 180 has
    # a representative in the same alphabet used to create the summaries.
    types = list(product((True, False), (10, 179.75, 180, 200)))
    witnesses = defaultdict(list)
    for rows in combinations_with_replacement(types, 3):
        summary = summarize(rows, historical=True)
        if summary[2] in (0, 1, 3):
            witnesses[summary].append(Counter(rows))
    for summary, populations in witnesses.items():
        parsed = ranks.read(record(*summary))
        for rows in combinations_with_replacement(types, 2):
            sample = Counter(rows)
            expected = min(sum((sample - full).values()) for full in populations)
            result = ranks.bound(parsed, rows)
            assert result["unmatched_min"] == expected, (summary, rows)
            if result["witness"]:
                assert result["witness"]["excess"] <= expected


@pytest.mark.parametrize(
    "args",
    [
        (4, 0, 0, (10, 20, 21)),  # p90 and p99 use the same index.
        (10, 0, 0, (50, 10, 10)),  # Decreasing order statistics.
        (4, 0, 0, (10, 200, 200)),  # No slow positions.
        (2, 0, 1, (10, 10, 10), 20),  # Checkout exceeds the global maximum.
        (2, 1, 2, (210, 210, 210), 40),  # Impossible even with a zero lower center.
        (2, 1, 2, (210, 210, 210), 210, 1),  # Only legacy would fit, but 4xx was counted.
    ],
)
def test_incompatible_summaries_abstain(args):
    assert ranks.read(record(*args)) is None
    assert ranks.bound(None, [(False, 5)]) is None


def test_large_total_uses_only_a_few_rank_intervals():
    parsed = ranks.read(record(999_999_999, 1, 200, (12, 40, 70), 16))
    result = ranks.bound(parsed, [(False, 300)] * 3)
    assert result["unmatched_min"] == 2


def test_only_the_original_user_line_is_accepted_and_only_aggregates_leave():
    raw = record(3, 0, 1, (10, 20, 20), 20)
    raw["messages"].extend([{"role": "assistant"}, {"role": "tool", "content": MARKER + "hidden"}])
    raw["before"] = {"requests": 10000, "id": "private"}
    parsed = ranks.read(raw)
    result = ranks.bound(parsed, [(True, 20)])
    assert result["requests"] == 3 and ranks.markdown(result) == ""
    assert "private" not in json.dumps([parsed, result], allow_nan=False)
    for invalid in ([(1, 2)], [(False, True)], [(False, -1)], [(False, float("nan"))], [(False, "5")]):
        assert ranks.bound(parsed, invalid) is None
    raw["messages"].insert(0, raw["messages"][0])
    assert ranks.read(raw) is None
