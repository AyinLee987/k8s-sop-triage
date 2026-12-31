"""Synthetic queues only. Replay every possible equal-budget draw on small examples."""

import json
from copy import deepcopy
from fractions import Fraction
from itertools import combinations
from random import Random

import pytest

from scripts import queue_policy as q

A, B = "frontend", "cartservice"


def choice(service=A, dispatch="send"):
    return {"service": service, "dispatch": dispatch}


def batch(n=6):
    pages, first, final, truth = {}, {}, {}, {}
    for i in range(n):
        k = f"q{i:03}"
        pages[k] = {
            "services": [A, B],
            "metrics": [
                {"name": "frontend-db_memory", "score": 10},
                {"name": "frontend_latency", "score": 9.9},
                {"name": "cartservice_cpu", "score": 6},
            ],
            "trace": [{"service": B}, {"service": A}],
        }
        first[k] = {**choice(), "read": "no", "priority": 10}
        final[k] = {"plain": choice(), "extra": choice()}
        truth[k] = {"service": A, "fault": "cpu"}
    return pages, first, final, truth


def test_freeze_has_one_tie_order_and_never_needs_trace():
    pages, first, _, _ = batch()
    for row in pages.values():
        del row["trace"]
    before = deepcopy((pages, first))
    order = sorted(pages)
    Random(202612332).shuffle(order)
    result = q.select(pages, first, 2)
    assert result["tie_order"] == order
    assert all(result[k] == order[:2] for k in q.BUDGETED)
    assert q.select(dict(reversed(pages.items())), first, 2) == result
    assert before == (pages, first)
    assert json.loads(json.dumps(result)) == result


def test_first_missing_is_last_by_priority_not_an_explicit_disagreement():
    pages, first, _, _ = batch()
    order = q.select(pages, first, 2)["tie_order"]
    first[order[0]] = None
    first[order[2]]["priority"] = 0
    first[order[4]].update(service=B, priority=100, read="yes", dispatch="hold")
    first[order[5]].update(service=B, priority=90, read="yes")
    frozen = q.select(pages, first, len(order))
    assert frozen["priority"][-2:] == [order[2], order[0]]
    assert frozen["disagree"] == order[4:] + order[1:4] + order[:1]
    assert all(frozen[key][-1] == order[0] for key in q.BUDGETED)
    assert frozen["free"] == order[4:]
    assert q.select(pages, first, 1)["disagree"] == [order[4]]


def test_gap_uses_distinct_services_and_relative_not_absolute_difference():
    pages, first, _, _ = batch(5)
    pages["q001"]["metrics"] = [
        {"name": "cartservice_cpu", "score": 100},
        {"name": "frontend_rtt", "score": 70},
    ]
    pages["q002"]["metrics"] = pages["q002"]["metrics"][:2]
    pages["q003"]["metrics"] = [{"name": "frontend_x", "score": 0}]
    pages["q004"]["metrics"] = [{"name": "frontend_q", "score": -2}]
    frozen = q.select(pages, first, 5)
    assert frozen["gap"][:2] == [
        k for k in frozen["tie_order"] if k in ("q003", "q004")
    ]
    assert frozen["gap"][2:] == ["q001", "q000", "q002"]
    assert frozen["disagree"][0] == "q001"
    pages["q001"]["metrics"][1]["score"] = -10
    assert q._baro(pages["q001"]["metrics"]) == ("cartservice", 1)


def test_priority_can_pass_when_rethinking_does_not_already_fix_the_error():
    args = batch()
    pages, first, final, truth = args
    truth["q000"]["service"] = B
    first["q000"].update(priority=100, read="yes")
    final["q000"]["extra"] = choice(B)
    pages["q001"]["metrics"][-1]["score"] = 9.8
    first["q001"]["service"] = B
    saved = deepcopy(args)
    result = q.score(*args, budget=1)
    assert args == saved
    assert json.loads(json.dumps(result)) == result
    assert result["selection"] == q.select(pages, first, 1)
    assert result["selection"]["gap"] == result["selection"]["disagree"] == ["q001"]
    assert result["totals"]["priority"]["hits"] == result["totals"]["free"]["hits"] == 6
    assert result["totals"]["plain"]["hits"] == 5
    assert result["decision"]["worth_replication"]
    assert result["random"]["expected_hits"] == [31, 6]
    assert result["totals"]["priority"]["conditional"]["send"]["extra_only_fix"] == 1
    assert result["totals"]["priority"]["vs_first"]["send"]["corrected_send"] == 2
    assert result["totals"]["priority"]["vs_plain"]["send"]["corrected_send"] == 1
    final["q000"]["plain"] = choice(B)
    tied = q.score(*args, budget=1)
    assert tied["totals"]["priority"]["conditional"]["send"]["both_fix"] == 1
    assert not tied["decision"]["beats_random"]
    assert not tied["decision"]["worth_replication"]


def test_more_hits_cannot_override_extra_damage():
    args = batch(8)
    pages, first, final, _ = args
    for k in ("q000", "q001"):
        final[k]["plain"] = choice(B)
        first[k]["priority"] = 100
    final["q002"]["extra"] = choice(B)
    first["q002"]["priority"] = 99
    for k in ("q003", "q004", "q005"):
        first[k]["service"] = B
        pages[k]["metrics"][-1]["score"] = 9.75
    decision = q.score(*args, budget=3)["decision"]
    assert all(
        decision[k]
        for k in ("beats_gap", "beats_disagree", "beats_random", "net_over_plain")
    )
    assert not decision["no_more_harm"] and not decision["worth_replication"]


def test_condition_on_registration_not_final_dispatch_and_keep_the_no_read_control():
    args = batch()
    _, first, final, _ = args
    for i, (original, plain, extra) in enumerate(
        ((B, A, A), (B, A, B), (B, B, A), (A, B, B), (A, B, A), (A, A, B))
    ):
        k = f"q{i:03}"
        first[k].update(service=original, dispatch="send" if i in (0, 3) else "hold")
        final[k].update(plain=choice(plain), extra=choice(extra, "hold"))
    result = q.score(*args, budget=2)
    all_extra = result["totals"]["extra"]
    both = all_extra["conditional"]
    assert both["paired"] == 6
    assert both["send"]["both_fix"] == both["send"]["both_harm"] == 1
    for mode in ("fix", "harm"):
        assert (
            both["hold"][f"plain_only_{mode}"]
            == both["hold"][f"extra_only_{mode}"]
            == 1
        )
    assert all_extra["vs_first"]["send"]["corrected"] == 1
    assert all_extra["vs_first"]["send"]["corrected_send"] == 0
    assert all_extra["vs_first"]["hold"]["corrected"] == 1
    assert all_extra["hold"] == {"n": 6, "hits": 3}
    assert result["totals"]["free"]["selected"] == 0
    assert result["totals"]["free"]["hits"] == result["totals"]["plain"]["hits"]


def test_missing_and_off_roster_cases_keep_full_denominators():
    args = batch()
    pages, first, final, truth = args
    first["q000"] = None
    final["q000"] = {"plain": None, "extra": None}
    pages["q001"]["trace"] = []
    final["q001"]["extra"] = None
    final["q002"]["plain"] = None
    pages["q003"]["trace"] = [{"service": "absent"}, {"service": A}]
    truth["q004"] = {"service": "absent", "fault": "memory"}
    pages["q004"]["trace"] = [{"service": "absent"}]
    pages["q005"]["trace"] = [{"service": A}]
    result = q.score(*args, budget=6)
    assert result["out_of_pool"] == ["q004"]
    assert all(row["n"] == 6 for row in result["totals"].values())
    assert result["totals"]["trace"]["hits"] == 1
    assert result["totals"]["trace"]["missing"] == 3
    priority = result["totals"]["priority"]
    assert priority["selected"] == 6 and priority["reads"] == 5
    assert priority["empty_reads"] == 1
    assert priority["missing"] == 2 and priority["conditional"]["paired"] == 3
    assert (
        priority["vs_plain"]["from_missing"] == priority["vs_plain"]["to_missing"] == 1
    )
    assert priority["vs_plain"]["send"]["corrected"] == 0
    assert priority["vs_plain"]["loss"] == 1
    assert sum(r["n"] for r in result["groups"]["pair"]) == 6
    assert sorted(r["n"] for r in result["groups"]["pair"]) == [1, 5]
    assert (
        sum(r["hits"]["priority"] for r in result["groups"]["fault"])
        == priority["hits"]
    )


@pytest.mark.parametrize("budget", [0, 1, 2, 3, 6])
def test_exact_uniform_expectation_matches_all_draws(budget):
    args = batch()
    pages, _, final, _ = args
    final["q000"]["plain"] = choice(B)
    final["q001"]["extra"] = choice(B)
    final["q002"]["extra"] = None
    draws = list(combinations(pages, budget))
    hits = sum(
        (v["extra" if k in selected else "plain"] or {}).get("service") == A
        for selected in draws
        for k, v in final.items()
    )
    stats = q.score(*args, budget=budget)["random"]
    assert Fraction(*stats["expected_hits"]) == Fraction(hits, len(draws))
    assert Fraction(*stats["expected_loss"]) == Fraction(2 * budget, len(pages))
    assert Fraction(*stats["expected_gain"]) == Fraction(budget, len(pages))


@pytest.mark.parametrize("issue", ["budget", "priority", "state", "roster", "orphan"])
def test_invalid_schedule_fails_closed(issue):
    args = batch()
    _, first, final, _ = args
    if issue == "priority":
        first["q000"]["priority"] = True
    elif issue == "state":
        first["q000"]["dispatch"] = "guess"
    elif issue == "roster":
        del final["q000"]
    elif issue == "orphan":
        first["q000"] = None
    with pytest.raises(ValueError):
        q.score(*args, budget=7 if issue == "budget" else 1)
