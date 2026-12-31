"""Synthetic R420 windows without trace files."""

import json
from copy import deepcopy

import pytest

from scripts.query_joint_score import assess, summarize


def _window(n, query, outer, both):
    row = {"n": n, "query": query, "outer": list(outer), "both": list(both)}
    return {
        "requests": row,
        "traces": deepcopy(row),
        "shuffle": {
            "blocks": int(n > 0),
            "exchangeable": 0,
            "changed": 0,
            "both": [both[0]] * 199,
        },
    }


def _fixture():
    before = _window(100, 30, (20, 39), (10, 29))
    after = _window(10, 4, (4, 5), (3, 4))
    after["shuffle"].update(exchangeable=1, changed=5, both=[3] * 9 + [2] * 190)
    return [before, after]


def test_rank_190_strict_and_rate_comparison_not_raw_counts():
    windows = _fixture()
    original = deepcopy(windows)
    assert assess(windows) == {
        "outer": True,
        "both": True,
        "p95": 2,
        "enough_changes": True,
    }
    assert original == windows
    windows[1]["shuffle"]["both"][9] = 3
    summary = assess(windows)
    assert summary["p95"] == 3 and not summary["both"] and summary["outer"]


def test_conservative_bound_and_independent_outer_check():
    _, after = _fixture()
    before = _window(100, 32, (20, 40), (10, 30))
    assert not assess([before, after])["both"]
    assert not assess([before, after])["outer"]
    before = _window(100, 30, (20, 40), (10, 15))
    assert assess([before, after])["both"]
    assert not assess([before, after])["outer"]


def test_three_observed_traces_not_three_requests_or_three_possible_hits():
    before, after = _fixture()
    before = _window(100, 5, (1, 4), (0, 2))
    after["traces"] = {"n": 9, "query": 3, "outer": [3, 4], "both": [2, 3]}
    after["shuffle"]["both"] = [1] * 199
    result = assess([before, after])
    assert result["outer"] and not result["both"]
    tiny = _window(10, 3, (2, 4), (2, 3))
    assert not assess([before, tiny])["outer"]


def test_exchangeability_threshold_uses_all_post_traces_only():
    windows = _fixture()
    windows[1]["shuffle"]["changed"] = 4
    assert assess(windows) == {
        "outer": True,
        "both": False,
        "p95": 2,
        "enough_changes": False,
    }


def test_distinct_requests_can_satisfy_margins_within_one_trace():
    before = _window(2, 1, (1, 2), (0, 1))
    before["traces"] = {"n": 1, "query": 1, "outer": [1, 1], "both": [0, 1]}
    assert not assess([before, _fixture()[1]])["both"]


def test_empty_windows_never_qualify():
    empty = _window(0, 0, (0, 0), (0, 0))
    before, after = _fixture()
    for windows in ([empty, after], [before, empty], [empty, empty]):
        result = assess(windows)
        assert not result["outer"] and not result["both"]


def test_advancement_counts_distinct_cases_for_each_method():
    cases = {k: _fixture() for k in ("c", "b", "a")}
    cases["b"][1]["shuffle"]["changed"] = 4
    out = summarize(cases)
    assert json.loads(json.dumps(out)) == out
    assert out["eligible"] == {"outer": ["a", "b", "c"], "both": ["a", "c"]}
    assert out["advance"] == {"outer": True, "both": False}
    cases["d"] = _fixture()
    assert all(summarize(cases)["advance"].values())


@pytest.mark.parametrize(
    "section,key,value",
    [
        ("requests", "both", [3, 2]),
        ("requests", "outer", [5, 11]),
        ("requests", "query", 2),
        ("traces", "n", 11),
        ("traces", "both", [2, 4]),
        ("traces", "query", True),
        ("shuffle", "both", [2] * 198),
        ("shuffle", "both", [5] * 199),
        ("shuffle", "changed", 11),
        ("shuffle", "exchangeable", 2),
    ],
)
def test_bad_counts_fail_closed(section, key, value):
    windows = _fixture()
    windows[1][section][key] = value
    with pytest.raises(ValueError):
        assess(windows)
