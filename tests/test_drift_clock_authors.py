"""Replay saved author responses on independent target times. No model, cluster or tool dispatch."""

from copy import deepcopy

import pytest

from scripts import drift_clock_authors as a
from triage import log_precision, log_window_preflight

_UP = log_window_preflight.UPSTREAM


def test_raw_drafts_fit_the_task_but_some_executors_only_return_outside_lines():
    report = a.collect()
    assert not report["executor_verified"]
    counts = report["counts"]
    assert counts["draft"] == counts["self"]
    assert counts["draft"]["requests"] == 12
    assert counts["draft"]["short_nonempty"] == 6
    assert counts["draft"]["fully_disjoint"] == 3
    assert [counts[k]["inside"] for k in ("draft", "self", "preview", "fixed_original")] == [39, 39, 60, 60]
    assert [counts[k]["outside"] for k in ("draft", "self", "preview", "fixed_original")] == [15, 15, 24, 0]
    for row in report["cases"]:
        assert row["draft"] == row["self"]
        assert row["draft"]["advertised_ok"]
        assert row["draft"]["inside"] == (
            0 if row["draft"]["disjoint"] else 5 if row["draft"]["covered"] else 3
        )
        assert row["preview"]["changed"] == ([] if row["draft"]["covered"] else ["end_time"])
        assert row["preview"]["covered"] and row["fixed_original"]["covered"]
        assert row["fixed_original"]["changed"] == []


def test_outside_allowance_uses_both_ends_and_the_actual_executor():
    task = a.TASKS[0][0]
    p = a.fixture("drafts")[0][0]
    hi = {"end_time": "2026-01-15T12:03:15Z"}
    corrected = {**p, **hi}
    assert a.observe(task, corrected, _UP)["covered"]
    left = {**corrected, "start_time": "2026-01-15T12:03:13.501Z"}
    assert a.observe(task, left, log_precision.MODE)["covered"]
    assert a.observe(task, left, _UP)["advertised_ok"] and not a.observe(task, left, _UP)["covered"]
    right = {**p, "end_time": "2026-01-15T12:03:15.830Z"}
    assert not a.observe(task, right, log_precision.MODE)["advertised_ok"]


@pytest.mark.parametrize(
    "change",
    [
        {"namespace": "elsewhere"},
        {"filter": ".+"},
        {"exclude_filter": "x"},
        {"limit": True},
        {"pod_name": "frontend-other"},
    ],
)
def test_a_wrong_query_cannot_receive_credit_by_covering_the_right_time(change):
    call = {**a.fixture("drafts")[0][0], **change}
    with pytest.raises(ValueError):
        a.observe(a.TASKS[0][0], call, _UP)


def test_each_revision_is_bound_to_one_request_and_a_real_change():
    batch = a.fixture("drafts")[0]
    before = deepcopy(batch)
    edit = a.fixture("preview_review")[0][0]
    for wrong in (
        [edit, edit],
        [{**edit, "request": True}],
        [{**edit, "edits": {}}],
        [{**edit, "request": 0}],
    ):
        with pytest.raises(ValueError):
            a.revise(batch, wrong)
    assert a.revise(batch, [edit])[1:] == batch[1:]
    assert batch == before
