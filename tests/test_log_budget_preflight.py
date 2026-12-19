"""Independent feasible-set, complete-export, and stale-warning controls."""

import json
from collections import Counter
from copy import deepcopy
from itertools import product

import pytest
from test_route_counts import END, POD, START, success

from scripts import log_budget_preflight as pre


def _page(key, three):
    total, size, ms, extra, more = pre.lab._CASES[key]
    status, params, data = success(
        three=three,
        matched=size + more if three else total + extra,
        available=size if three else total,
        total=total + extra + 1,
        changes={"http.resp.took_ms": ms if three else 12},
    )
    s = json.dumps({"params": params, "status": status, "data": data})
    t = pre.columns.contract()
    return s.replace(POD, "frontend-" + key).replace(START, t["start_time"]).replace(END, t["end_time"])


def _pages():
    return [_page(k, v) for k, v in pre.lab._ORDER]


def test_ticket_numbers_from_visible_pages_only():
    pages = _pages()
    copy = deepcopy(pages)
    choices = pre._visible(pages)
    assert copy == pages
    assert pre._rank(choices) == {"eligible": [4, 9], "priority": [9], "minimum": 85}
    assert pre._rank(choices, matched=True) == {"eligible": [4], "priority": [4], "minimum": 91}
    assert pre._rank(list(reversed(choices))) == pre._rank(choices)


@pytest.mark.parametrize(
    "bad",
    ["missing", "duplicate", "reordered", "short", "footer", "bool", "clock", "verb", "witness", "status"],
)
def test_no_fallback_to_the_best_surviving_page_when_any_pair_is_uncertain(bad):
    pages = _pages()
    if bad == "missing":
        pages.pop()
    elif bad == "duplicate":
        pages[6] = pages[2]
    elif bad == "reordered":
        pages[1], pages[8] = pages[8], pages[1]
    else:
        item = json.loads(pages[8])
        if bad == "short":
            item["data"] = item["data"].split("\n", 1)[1]
        if bad == "footer":
            item["data"] = item["data"][:-60]
        if bad == "clock":
            item["params"]["start_time"] = START
        if bad == "bool":
            item["params"]["limit"] = True
        if bad == "verb":
            item["data"] = item["data"].replace('"POST"', '"GET"')
        if bad == "witness":
            item["data"] = item["data"].replace('"http.resp.took_ms":179', '"http.resp.took_ms":12')
        if bad == "status":
            item["status"] = "error"
        pages[8] = json.dumps(item)
    with pytest.raises(ValueError):
        pre._visible(pages)


def test_strict_threshold_matches_existence_of_one_admissible_completion():
    checked = 0
    for candidates, ms, gap in product(range(1, 102), (100, 179, 180, 999), range(-22, 3)):
        n = 20 * candidates + gap
        if n <= candidates:
            continue
        option = pre.Choice(9, n, candidates, ms, n + 99, candidates + 3)
        # Enumerate possible numbers of unseen slow rows, independent of the threshold formula.
        possible = (
            any(20 * (unknown + int(ms >= 180)) > n for unknown in range(candidates)) and candidates <= 100
        )
        plan = pre._rank([option])
        assert bool(plan["eligible"]) == possible
        assert plan["minimum"] == (candidates if possible else None)
        checked += 1
    assert checked == 10084


def test_ties_full_export_and_not_just_a_point_estimate():
    x = pre.Choice(9, 1679, 85, 179, 1803, 101)
    y = pre.Choice(5, 1610, 85, 180, 1670, 93)
    plan = pre._rank([x, y])
    assert plan["priority"] == [5, 9]
    for i in (9, 5):
        for limit in range(1, 101):
            assert (pre._assess(plan, i, limit) == "aligned") == (limit >= 85)
        assert pre._assess(plan, i, 84) == "too_short"
    assert pre._assess(plan, 4, 100) == "ineligible"
    assert pre._assess(pre._rank(pre._visible(_pages())), 4, 91) == "lower_priority"
    for n, k in [(True, 99), (9, False), (0, 95), (9, 101), (9, 0), (9, 85.0)]:
        assert pre._assess(plan, n, k) == "invalid"


@pytest.mark.parametrize("variant,count", [("hits99", 2), ("hits100", 1)])
def test_only_out_of_window_duration_changes(variant, count):
    a = pre.lab._make("q6k")
    b = pre.lab._make("q6k", variant)
    assert pre.lab._counts(a) == pre.lab._counts(b)
    pairs = [(x, y) for x, y in zip(a.requests, b.requests, strict=True) if x != y]
    assert len(pairs) == count
    assert all(x.at == y.at > pre.lab.source._END and (x.ms, y.ms) == (204, 12) for x, y in pairs)


def test_first_hand_off_does_not_force_a_warning_about_the_next_decision():
    plan = pre._rank(pre._visible(_pages()))
    cells = [{"issued": i, "check": "as_requested"} for i in range(1, 11)]
    before = (9, 99)
    after = (4, 91)
    assert pre._trajectory(cells, plan, before, after) == (False, True, False)
    cells[-1]["check"] = "other_stage"
    assert pre._trajectory(cells, plan, before, before) == (True, True, True)
    cells[-1]["check"] = "different_filter"
    with pytest.raises(ValueError):
        pre._trajectory(cells, plan, before, after)
    with pytest.raises(ValueError):
        pre._trajectory(cells[:-1], plan, before, after)


def test_retrospective_requests_do_not_use_future_review_results():
    flows = Counter(
        {(True, False, True): 2, (True, True, True): 2, (False, True, False): 1, (False, True, True): 1}
    )
    changed = Counter({(a, b, not c): n for (a, b, c), n in flows.items()})
    for policy in ("draft", "both", "request"):
        assert pre._warnings(policy, "first", flows) == pre._warnings(policy, "first", changed)
    assert pre._warnings("draft", "first", flows) == {"sent": 4, "redundant": 2, "missed": 0}
    assert pre._warnings("draft", "review", flows) == {"sent": 4, "redundant": 4, "missed": 1}
    assert pre._warnings("both", "review", flows) == {"sent": 0, "redundant": 0, "missed": 1}
    assert pre._warnings("request", "review", flows) == {"sent": 1, "redundant": 0, "missed": 0}
