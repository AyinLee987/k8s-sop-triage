"""Indistinguishable aggregate checks on the two retained-log allocations."""

from collections import Counter
from itertools import product

from test_log_budget_preflight import _pages
from test_log_rotation_repro import _api

from scripts import log_budget_limits as lab


def test_eligible_is_not_a_ranking_by_misses_allowed():
    choices = lab.preflight._visible(_pages())
    plan = lab._screen(choices)
    assert plan == lab._screen(list(reversed(choices)))
    assert plan["priority"] == [9]
    assert plan["most_misses_allowed"] == [4]
    d = plan["details"]
    assert d[9] == {"needed": 84, "unseen": 84, "need_from_unseen": 84, "may_miss": 0}
    assert d[4] == {"needed": 51, "unseen": 78, "need_from_unseen": 50, "may_miss": 28}
    outcomes = Counter()
    for missed4, missed9 in product(range(79), range(85)):
        pair = (20 * (79 - missed4) > 1000, 20 * (84 - missed9) > 1679)
        assert pair == (missed4 <= d[4]["may_miss"], missed9 <= d[9]["may_miss"])
        outcomes[pair] += 1
    assert set(outcomes) == set(product((False, True), repeat=2)) and sum(outcomes.values()) == 6715
    assert lab._screen([]) == {"details": {}, "priority": [], "most_misses_allowed": []}


def test_only_two_durations_change_and_two_pooled_monitor_outputs_are_equal():
    a, b = [lab.replicas(low=v, within=v) for v in (False, True)]
    changed = []
    for pod in a:
        for x, y in zip(a[pod].wire.splitlines(), b[pod].wire.splitlines(), strict=True):
            if x != y:
                before, after = (179, 180) if pod == "q6k" else (180, 179)
                assert x.replace(f'"http.resp.took_ms":{before},', f'"http.resp.took_ms":{after},') == y
                changed.append(pod)
    assert sorted(changed) == ["q6k", "r2x"]
    assert lab._monitor(a) == lab._monitor(b)
    assert lab._monitor({"r2x": a["r2x"]}) != lab._monitor({"r2x": b["r2x"]})


def test_independent_filtered_results_for_four_combinations():
    for low, within in product((False, True), repeat=2):
        replicas = lab.replicas(low=low, within=within)
        calls = []
        api = _api(calls)
        for key, limit, count in (("r2x", 91, 51 - int(low)), ("q6k", 85, 83 + int(within))):
            _, _, body = lab.lab.source._query(
                api,
                replicas[key],
                "post_three",
                pod="frontend-" + key,
                total=len(replicas[key].requests) + 1,
                limit=limit,
            )
            assert len(body.splitlines()) == (79 if key == "r2x" else 85)
            assert sum('"http.resp.took_ms":179,' not in line for line in body.splitlines()) == count


def test_same_author_actions_can_improve_or_degrade_the_evidence():
    for a, b in product((False, True), repeat=2):
        scores = lab._scores({4: {"rows": 79, "proves": a}, 9: {"rows": 85, "proves": b}}, {"priority": [9]})
        assert scores["before"] == {"aligned": 4, "proves": 2 * a + 4 * b, "limits": 522, "shown": 498}
        assert scores["after"] == {"aligned": 5, "proves": a + 5 * b, "limits": 516, "shown": 504}
