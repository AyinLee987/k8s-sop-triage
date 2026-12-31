"""Synthetic span forests for the independent R419 ledger check."""

import pytest

from scripts.query_path_check import check

CUT = 1_700_000_000_000_000
FIND = "find ts.Route"
LEADER = ("route", FIND)


def span(sid, parent, op, left, right, service="route", trace="t"):
    return (trace, sid, parent, service, op, CUT + left, right - left)


def test_nested_queries_overlap_and_nearest_http():
    rows = [
        span("root", None, "GET /routes", 0, 100),
        span("mid", "root", "repository", 1, 99),
        span("q1", "mid", FIND, 2, 24),
        span("q2", "q1", FIND, 4, 10),
        span("q3", "root", "find different", 20, 33),
        span("q4", "mid", "find ts.Other", 42, 55),
        span("q5", "mid", "findNonQuery", 1, 98),
        span("inner", "mid", "PATCH /inner", 60, 90),
        span("child", "inner", FIND, 62, 85),
        span("zero", "inner", FIND, 88, 88),
        span("unrelated", None, "POST /z", 0, 20),
        span("other", "unrelated", "find ts.Other", 1, 9),
    ]
    expected = {("t", "root"): [1, 2, 44], ("t", "inner"): [1, 2, 23]}
    check(rows[::-1], LEADER, CUT, expected)
    with pytest.raises(ValueError, match="attribution"):
        check(rows, LEADER, CUT, {**expected, ("t", "root"): [1, 2, 45]})


@pytest.mark.parametrize(
    ("left", "right", "window"),
    [
        (-600_000_000, -1, 0),
        (-600_000_001, -1, None),
        (-1, 0, None),
        (0, 59_999_999, 1),
        (0, 60_000_000, None),
        (0, 0, 1),
    ],
)
def test_http_must_be_complete_and_end_exclusive(left, right, window):
    at = min(right, max(left, -1))
    rows = [span("h", None, "PUT /r", left, right), span("q", "h", FIND, at, at)]
    expected = {} if window is None else {("t", "h"): [window, 1, 0]}
    check(rows, LEADER, CUT, expected)


def test_every_link_must_be_nested_same_service_and_resolved():
    rows = [
        span("root", "", "HEAD /r", 1, 150),
        span("a", "root", "intermediate", 10, 40),
        span("q1", "a", FIND, 9, 24),
        span("q2", "a", FIND, 15, 50),
        span("b", "root", "dispatch", 5, 160),
        span("q3", "b", FIND, 8, 10),
        span("c", "root", "client", 10, 35, "other"),
        span("q4", "c", FIND, 12, 30),
        span("q5", "missing", FIND, 9, 16),
        span("q6", "root", FIND, 30, 20),
        span("q7", "q8", FIND, 10, 10),
        span("q8", "q7", "loop", 10, 10),
        span("e", "root", "GET no-path", 20, 40),
        span("q9", "e", FIND, 21, 39),
        span("q10", "a", FIND, 10, 40, "other"),
    ]
    check(rows, LEADER, CUT, {("t", "root"): [1, 1, 18]})


def test_identifier_scope_includes_repeated_rows_outside_the_window():
    rows = []
    for t in ("ok", "dup_root", "dup_child", "dup_mid", "", None):
        rows.extend(
            [
                span("h", None, "DELETE /r", -80, -1, trace=t),
                span("m", "h", "hop", -60, -2, trace=t),
                span("q", "m", FIND, -55, -15, trace=t),
                span("", "m", FIND, -50, -12, trace=t),
            ]
        )
    for t, duplicate in (("dup_root", "h"), ("dup_child", "q"), ("dup_mid", "m")):
        rows.append(span(duplicate, None, "other", 80_000_000, 80_000_005, "other", t))
    check(rows, LEADER, CUT, {("ok", "h"): [0, 1, 40]})


def test_deep_chain_iterative_and_missing_result_rejected():
    rows = [span("s0", None, "OPTIONS /r", 0, 10)]
    rows.extend(span(f"s{i}", f"s{i - 1}", "internal", 0, 10) for i in range(1, 1101))
    rows.append(span("q", "s1100", FIND, 0, 10))
    check(rows, LEADER, CUT, {("t", "s0"): [1, 1, 10]})
    with pytest.raises(ValueError):
        check(rows, LEADER, CUT, {})
