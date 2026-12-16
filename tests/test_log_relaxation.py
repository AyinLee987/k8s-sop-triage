"""Independent enumeration on a small alphabet. No executed user regular expressions."""

import json
from collections import defaultdict
from copy import deepcopy
from itertools import combinations_with_replacement, product

import pytest
from test_log_stages import ARGS, POD, STAMP, TERM, page, record

from scripts import log_relaxation as cli
from triage import log_relaxation as log


def _outcomes(inc, exc, time, lines):
    def hit(p, line):
        return bool(p) and any(item.lower() in line for item in p.split("|"))

    types = {
        (not inc or hit(inc, line), hit(exc, line), inside)
        for line in lines
        for inside in ([True, False] if time else [True])
    }
    empty = [(i, e, t) for i, e, t in types if not (i and not e and t)]
    results = defaultdict(lambda: [set() for _ in range(5)])
    for n in range(5):
        for rows in combinations_with_replacement(empty, n):
            key = (n, sum(i for i, _, _ in rows), sum(i and e for i, e, _ in rows))
            full = sum(t for _, _, t in rows)
            no_inc = sum(t and not e for _, e, t in rows)
            no_exc = sum(t and i for i, _, t in rows)
            for column, value in zip(
                results[key], (full, no_inc, no_exc, full - no_inc, full - no_exc), strict=True
            ):
                column.add(value)
    return results


def _enumerate():
    count = 0
    lines = ["".join(s) for n in range(7) for s in product("ab#", repeat=n)]
    patterns = [None, "a", "b", "A", "ab", "aa", "ba", "a|b", "a|ab", "ba|ab"]
    for inc, exc, time in product(patterns, patterns, (False, True)):
        params = {
            **ARGS,
            "filter": inc,
            "exclude_filter": exc,
            "start_time": "-1" if time else None,
            "limit": 1,
        }
        for (n, m, x), sets in _outcomes(inc, exc, time, lines).items():
            count += 1
            actual = log.compare(params, total=n, matched=m, excluded=x)
            choices = {tuple(o["clear"]): o for o in actual["options"]}
            full, first, second, missing1, missing2 = sets

            def values(pair):
                return set(range(pair[0], pair[1] + 1))

            assert values(actual["without_text"]) == full
            expected = []
            for key, eligible, missing in (("filter", first, missing1), ("exclude_filter", second, missing2)):
                if params[key]:
                    choice = choices[(key,)]
                    assert values(choice["eligible"]) == eligible
                    assert values(choice["additional_if_clear_both"]) == missing
                    if not max(missing) and max(full):
                        expected.append([key])
            if max(full) and not expected:
                expected.append(["filter", "exclude_filter"])
            assert actual["minimal"] == expected
    return count


def test_all_attainable_counts_on_small_pages():
    assert _enumerate() == 3616


def test_equal_marginal_bounds_do_not_prove_the_same_rows_survive():
    def compare(inc, exc):
        return log.compare({**ARGS, "filter": inc, "exclude_filter": exc}, total=5, matched=0, excluded=0)

    a, b = compare("err", "error"), compare("error", "err")
    for row in (a, b):
        assert row["without_text"] == row["options"][0]["eligible"] == [0, 5]
    assert a["options"][0]["additional_if_clear_both"] == [0, 0]
    assert b["options"][0]["additional_if_clear_both"] == [0, 5]
    assert a["minimal"] == [["filter"]]
    assert b["minimal"] == [["filter", "exclude_filter"]]


def test_same_relative_window_is_frozen_and_the_display_cap_is_irrelevant():
    assert log.compare(ARGS, total=2000, matched=2000, excluded=0)["without_text"] == [0, 0]
    assert log.compare(ARGS, total=2000, matched=2000, excluded=100)["without_text"] == [0, 100]


def test_opaque_expression_reuse_and_impossible_counters():
    params = {**ARGS, "filter": "e.*", "exclude_filter": "e.*"}
    assert log.compare(params, total=3, matched=0, excluded=0)["minimal"] == [["filter"]]
    with pytest.raises(ValueError):
        log.compare({**ARGS, "filter": "error", "exclude_filter": "err"}, total=5, matched=3, excluded=2)
    with pytest.raises(ValueError):
        log.compare(ARGS, total=True, matched=1, excluded=0)


def test_verified_page_and_archive_must_match_before_report():
    source = page(multi=True)
    raw = record(source)
    with pytest.raises(ValueError):
        log.inspect(raw)
    raw["tool_calls"][0]["result"]["data"] = source[1]
    original = deepcopy(raw)
    rows = log.inspect(raw)
    assert raw == original and rows[0]["multiple_containers"]
    assert rows[0]["call"] == rows[0]["turn"] == 1 and rows[0]["visible_from"] == 2
    data = {"runs": {"demo": rows}, "summary": cli.summarize({"demo": rows})}
    out = cli.render(data) + json.dumps(data)
    for marker in (POD, STAMP, TERM, "-60", "tool_call_id", "private"):
        assert marker not in out
    raw["messages"][1]["tool_calls"] = [{"id": "0"}]
    with pytest.raises(ValueError):
        log.inspect(raw)
