"""Independent indexed-row oracle for effective versus requested bounds."""

from itertools import product
from types import SimpleNamespace

import pytest
from test_log_stages import ARGS

from triage import log_window_delta as delta

START = "2026-01-01T00:00:00.500Z"
END = "2026-01-01T08:00:01.300+08:00"
BASE = 1767225600000
WINDOW = (BASE, BASE + 1000)
ARGS_MS = {**ARGS, "start_time": START, "end_time": END, "filter": "ok", "exclude_filter": "skip"}


def line(t, content="ok"):
    return SimpleNamespace(timestamp_ms=t, content=content)


def membership(a, b, unknown):
    return {
        "shared": len(a & b),
        "effective_only": len(a - b),
        "requested_only": len(b - a),
        "effective_unverified": len(unknown & a),
        "requested_unverified": len(unknown & b),
    }


def test_reverse_scan_matches_forward_tail_even_with_identical_rows():
    for stamps in product((None, 0, BASE, BASE + 500, BASE + 1000, BASE + 1300, BASE + 1301), repeat=3):
        entries = sorted(stamps, key=lambda t: t or 0)
        rows = [line(t) for t in entries]
        bypass = {i for i, t in enumerate(entries) if not t}
        old = [i for i, t in enumerate(entries) if not t or BASE <= t <= BASE + 1000]
        new = [i for i, t in enumerate(entries) if not t or BASE + 500 <= t <= BASE + 1300]
        for limit in (1, 2, None):
            shown = old[-(limit or 3) :]
            result = ([rows[i] for i in shown], len(old), False, False, 0, 0)
            info = delta.observe(rows, {**ARGS_MS, "limit": limit}, WINDOW, result)
            assert not info["aligned"] and not info["collapsed"]
            assert info["eligible"] == membership(set(old), set(new), bypass)
            assert info["displayed"] == membership(set(shown), set(new[-(limit or 3) :]), bypass)


def test_hidden_change_and_same_size_swap_are_distinct():
    mid = line(BASE + 750)
    early = line(BASE + 100)
    late = line(BASE + 1210)
    result = ([mid], 2, False, False, 0, 0)
    args = {**ARGS_MS, "limit": 1}
    assert delta.observe([early, mid], args, WINDOW, result)["effect"] == "limited"
    info = delta.observe([early, mid, late], args, WINDOW, result)
    assert info["effect"] == "same_size_swap"
    assert "行数相同" in delta.describe(info) and "ok" not in delta.describe(info)
    assert delta.observe([early, mid], args, WINDOW, ([line(BASE + 750)], 2, False, False, 0, 0)) is None


def test_apply_both_text_predicates_before_comparing_clocks():
    rows = [line(None), line(BASE, "skip ok"), line(BASE + 250, "different"), line(BASE + 1100)]
    result = ([rows[0]], 1, False, False, 1, 1)
    info = delta.observe(rows, ARGS_MS, WINDOW, result)
    assert info["effect"] == "size_change" and info["eligible"]["requested_only"] == 1
    assert info["eligible"]["effective_only"] == 0 and "绕过" in delta.describe(info)
    assert delta.observe(rows[::-1], ARGS_MS, WINDOW, result) is None
    assert delta.observe(rows, ARGS_MS, WINDOW, ([rows[0]], 1, False, False, 2, 0)) is None


@pytest.mark.parametrize(
    "patch",
    [
        {"filter": "(foo)*"},
        {"start_time": START.replace(".500", ".5000001")},
        {"start_time": "-60", "end_time": None},
        {"end_time": START},
        {"namespace": "private"},
    ],
)
def test_do_not_extrapolate_unsupported_conditions(patch):
    assert delta.observe([], {**ARGS_MS, **patch}, WINDOW, ([], 0, False, False, 0, 0)) is None


def test_never_redetermine_the_effective_clock_from_params():
    result = ([], 0, False, False, 0, 0)
    assert not delta.observe([], ARGS_MS, (BASE, BASE + 500), result)
    exact = delta.observe([], ARGS_MS, (BASE + 500, BASE + 1300), result)
    assert exact["aligned"] and not delta.describe(exact)
    assert not delta.describe(None)
