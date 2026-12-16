"""Priority decisions use the captured window and only the rows from that invocation."""

import pytest
from test_log_window_delta import ARGS_MS, BASE, WINDOW, line

from triage import log_observer as observer


def _measure(rows, window=WINDOW, *, selected=(), miss=0, drop=0, current="read", **params):
    reads = [(False, (current, len(rows), False, 0)), (True, ("read", 0, False, 0))]
    return observer._measure(
        rows, {**ARGS_MS, **params}, window, (list(selected), len(selected), False, False, miss, drop), reads
    )


def test_two_empty_pages_can_switch_which_text_predicate_is_responsible():
    rows = [line(BASE, "different"), line(BASE + 1100, "skip ok")]
    item = _measure(rows, miss=1, drop=1)
    assert item["check"] == "precision" and item["if_aligned"]["check"] == "exclude"
    assert item["delta"]["effect"] == "unchanged"
    note = observer.describe(
        {
            **item,
            "current": "read",
            "previous": "read",
            "current_rows": 2,
            "previous_rows": 0,
            "multiple_containers": False,
        }
    )
    assert "时间精度" in note and "仍为空" in note and "只移除排除" in note
    assert "skip" not in note and "different" not in note


def test_do_not_relax_text_when_precision_alone_would_return_a_row():
    rows = [line(BASE, "different"), line(BASE + 1100)]
    item = _measure(rows, miss=1)
    assert item["check"] == "precision" and item["delta"]["effect"] == "empty_to_rows"
    assert item["if_aligned"] is None
    assert _measure(rows, miss=1, selected=[rows[1]], window=(BASE + 500, BASE + 1300)) is None


def test_current_read_unknown_blocks_all_timing_and_text_explanations():
    rows = [line(BASE), line(BASE + 1100)]
    for current in ("failed", "unknown"):
        result = _measure(rows, selected=[rows[0]], current=current)
        assert result["check"] == "source" and "delta" not in result
    result = _measure(rows, selected=[rows[0]])
    assert result["check"] == "precision" and result["delta"]["effect"] == "same_size_swap"


@pytest.mark.parametrize("change", [{"start_time": "2026-01-01T00:00:00.5000001Z"}, {"filter": "unverified.*"}])
def test_no_substitute_clock_or_regex_for_an_unsupported_measurement(change):
    assert _measure([line(BASE, "other")], miss=1, **change) is None


def test_unaffected_positive_page_produces_no_message():
    rows = [line(BASE + 700)]
    assert _measure(rows, selected=rows) is None
