"""Counterexamples to treating independent time hits as a complete set of observations."""

import json
from copy import deepcopy
from itertools import product

import pytest
from test_currency_timing import EPOCH_MS, MONEY, currency, example, visible

from scripts import series_coverage as cli
from triage import reported_series
from triage import series_coverage as coverage


def _brute(graph, i=0, used=frozenset()):
    if i == len(graph):
        return 0
    return max(
        [_brute(graph, i + 1, used)] + [1 + _brute(graph, i + 1, used | {j}) for j in graph[i] if j not in used]
    )


def test_exhaust_all_three_by_four_graphs_and_independent_upper_bound_certificates():
    for pattern in product((0, 1), repeat=12):
        graph = [[j for j in range(4) if pattern[4 * i + j]] for i in range(3)]
        links, missing, group, entries = coverage._matching(graph)
        assert len(links) == len(set(links.values())) == _brute(graph)
        assert all(j in graph[i] for i, j in links.items())
        assert missing == {i for i, r in enumerate(graph) if not r}
        assert group.isdisjoint(missing)
        assert entries == {j for i in group for j in graph[i]}
        assert 3 - len(links) == len(missing) + len(group) - len(entries)


def test_reassignment_beats_greedy_and_durations_can_be_identical():
    assert coverage._matching([[0, 1], [0]])[0] == {0: 1, 1: 0}
    links, missing, group, entries = coverage._matching([[0], [0], [], [1]])
    assert len(links) == 2 and missing == {2} and group == {0, 1} and entries == {0}


@pytest.mark.parametrize("delta,hit", [(-500001, False), (-500000, True), (500000, True), (500001, False)])
def test_inclusive_printed_gap_tolerance_is_not_citation_clock_precision(delta, hit):
    edges = coverage._graph([10], [100], [100 + 10_000_000 + delta], 500_000)
    assert edges == ([[0]] if hit else [[]])


def test_prior_row_can_be_reused_and_can_be_earlier_than_the_closest_row():
    ends = [11_000_000, 21_000_000]
    assert coverage._graph([10, 20], [9_000_000, 1_000_000], ends, 0) == [[0], [1]]
    assert coverage._graph([1], [11_000_001], ends[:1], 2_000_000) == [[]]
    assert coverage._graph([1], [11_000_000], ends[:1], 1_000_000) == [[0]]


def _payment(i):
    return {
        "time": EPOCH_MS + i,
        "message": "PaymentService#Charge invoked with request private",
        "severity": "info",
    }


def _example(*, extra=(), count=5):
    return example(
        {MONEY: [currency(100)], "paymentservice": [_payment(110), _payment(120)]},
        obj="checkoutservice",
        home=f"{count} 单，最后一次下游响应→payment 开始处理 为 20/10/30/10/40 ms",
        order="private",
        extra=extra,
    )


def test_keep_original_order_and_duplicate_positions_with_no_median_error():
    raw = _example()
    original = deepcopy(raw)
    result = coverage.inspect(raw)
    assert raw == original
    (sample,) = result["series"]
    assert result["entries"] == 2 and result["prior_rows"] == 1
    assert sample["basis"] == "root_causes.0.evidence.0"
    first = sample["bounds"][0]
    assert first["no_candidate"] == [3, 5] and first["competing_positions"] == [2, 4]
    assert first["individual"] == 3 and first["distinct"] == 2 and first["uncovered_min"] == 3
    assert first["competing_entries"] == [{"call": 2, "line": 1, "visible_from": 2}]
    assert not reported_series.inspect(raw, coverage.trajectory.review(raw))
    output = cli.render({"runs": 1, "indexed": [{"run": "case", **result}]}) + json.dumps(result)
    assert not any(k in output for k in ("private", "03:04", str(EPOCH_MS), "20/10", "tool_call"))
    assert "无法指定" in output


def test_json_field_order_cannot_create_an_extra_payment_but_multiplicity_on_one_page_survives():
    row = dict(reversed(_payment(110).items()))
    single = visible("paymentservice", [row])
    twice = visible("paymentservice", [row, row])
    assert coverage.inspect(_example(extra=[single, single]))["entries"] == 2
    result = coverage.inspect(_example(extra=[twice, single]))
    assert result["entries"] == 3
    assert result["series"][0]["bounds"][0]["distinct"] == 3


@pytest.mark.parametrize(
    "issue", ["missing", "count", "graded", "record", "compacted", "reply", "unknown_marker"]
)
def test_no_verified_index_when_input_or_sample_is_unavailable(issue):
    raw = _example(count=4 if issue == "count" else 5)
    if issue == "missing":
        raw.pop("tool_calls")
    if issue == "graded":
        raw[next(iter(coverage.grading_feedback.FIELDS))] = None
    if issue == "record":
        raw["record_only"] = True
    if issue == "compacted":
        raw["num_compactions"] = 1
    if issue == "reply":
        raw["messages"][1]["tool_call_id"] = "private"
    if issue == "unknown_marker":
        raw["messages"][1]["content"] = raw["messages"][1]["content"].replace("Charge invoked", "Not invoked")
    assert not coverage.inspect(raw)
