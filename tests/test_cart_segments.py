"""Counterfactual AddItem query replays, with no real cluster, clock, or dependencies."""

import json
from collections import Counter
from copy import deepcopy
from itertools import permutations

import pytest
from test_cart_segments_capture import rows as rows  # noqa: PLC0414 - shared synthetic capture

from experiments.business import cart_segments as experiment
from triage import cart_segment_review as review


def test_equal_budgets_separate_first_risk_from_a_decisive_change(rows):
    frozen = deepcopy(rows)
    results = experiment.evaluate(rows)
    assert rows == frozen
    two = results["verified_adjacent"]
    three = results["allow_internal_gap"]
    assert two["summary"] == {
        "cases": 9,
        "per_arm": 2,
        "changed_queries": 7,
        "old_resolved": 2,
        "new_resolved": 9,
        "resolved_after_change": 7,
        "already_resolved_despite_risk": 0,
        "keep": 2,
        "add": 3,
        "replace": 4,
    }
    assert three["summary"] == {
        "cases": 12,
        "per_arm": 3,
        "changed_queries": 10,
        "old_resolved": 4,
        "new_resolved": 12,
        "resolved_after_change": 8,
        "already_resolved_despite_risk": 2,
        "keep": 2,
        "add": 3,
        "replace": 7,
    }
    for track in (two, three):
        for case in track["replays"]:
            old, new = case["old"]["steps"], case["new"]["steps"]
            assert len(old) == len(new) == track["summary"]["per_arm"]
            assert old[0] == new[0] and old[0]["taken"] == "store"
            if case["case"] in ("S01", "S09"):
                assert old == new and case["guarantee_lost_at"] is None and old[1]["already_resolved"]
                assert case["edit"] == "keep"
                continue
            assert old[1]["taken"] == "caller" and new[1]["taken"] == "read"
            assert case["guarantee_lost_at"] == 2
            assert [s["taken"] for s in old[2:]] == [s["taken"] for s in new[2:]]
            recovered = case["old"]["final"]["answer_ms"] is None
            assert case["resolved_by_substitution_at"] == (2 if recovered else None)
    assert {
        r["case"] for r in three["replays"] if r["guarantee_lost_at"] and not r["resolved_by_substitution_at"]
    } == {"S03", "S05"}


def test_invisible_gap_defeats_even_an_exact_match_in_a_finite_question_bank(rows):
    results = experiment.evaluate(rows)
    pairs = results["indistinguishable"]
    assert [p["possible_splits"] for p in pairs] == [201, 401, 201]
    assert [p["unassigned_ms"] for p in pairs] == [200, 400, 100]
    assert [p["wrong_if_forced_write_ms"] for p in pairs] == [200, 400, 200]
    assert [p["observed_write_ms"] for p in pairs] == [0, 0, 100]
    # Even an asymmetric test schedule must not enable a lookup by duration.
    assert review.infer(400, [("store", 263)], adjacent=True)["assignments"] == 264
    split = review.infer(400, [("store", 400), ("read", 200)])
    assert split["answer_ms"] is None and split["reads_needed"] == 1
    assert split["causes"] == [["read", "gap"], ["read", "write"], ["read", "gap", "write"]]
    for row in rows[9:]:
        with pytest.raises(ValueError):
            experiment._case(row, adjacent=True)


def test_every_fixed_order_and_best_after_the_fact_are_counted(rows):
    results = experiment.evaluate(rows)
    assert Counter(x["resolved"] for x in results["verified_adjacent"]["orders"]) == {9: 10, 2: 2}
    assert Counter(x["resolved"] for x in results["allow_internal_gap"]["orders"]) == {12: 12, 5: 6, 4: 6}
    assert Counter(x["resolved"] for x in results["two_reads_without_guarantee"]) == {5: 6, 4: 4, 2: 2}
    # Independent oracle based on what each two-read path actually resolved.
    outcomes = {}
    for first, last in permutations(review.SOURCES, 2):
        for i, row in enumerate(rows):
            run = experiment.replay(*experiment._probe(row), (first, last))
            outcomes[i, first, last] = (run["steps"][0]["ms"], int(run["final"]["answer_ms"] is not None))
    best = 0
    for first in review.SOURCES:
        groups = {}
        for (i, op, last), (reply, exact) in outcomes.items():
            if op == first:
                groups.setdefault((rows[i]["outer"][1], reply), Counter())[last] += exact
        best = max(best, sum(max(g.values()) for g in groups.values()))
    per_case = sum(max(v[1] for (i, *_), v in outcomes.items() if i == n) for n in range(len(rows)))
    assert (best, per_case) == (6, 9)
    for order in (rows, list(reversed(rows))):
        assert experiment._hindsight(order) == {
            "best_adaptive_on_these_rows": best,
            "best_with_case_known_before_reads": per_case,
        }


def test_query_picker_cannot_see_which_case_or_the_next_two_readings(rows, monkeypatch):
    sent = []
    original = review.at_dispatch

    def spy(total, history, op, *, budget, adjacent):
        sent.append((total, tuple(history), op, budget, adjacent))
        return original(total, history, op, budget=budget, adjacent=adjacent)

    monkeypatch.setattr(review, "at_dispatch", spy)
    paths = []
    for row in (rows[5], rows[9], rows[11]):
        source = dict(row, request="private")
        sent.clear()
        run = experiment.replay(*experiment._probe(source), ("store", "caller", "write"), repair=True)
        assert sent == [
            (400, (), "store", 3, False),
            (400, (("store", 400),), "caller", 3, False),
            (400, (("store", 400), ("read", 200)), "write", 3, False),
        ]
        assert "private" not in json.dumps(run)
        paths.append(run["steps"])
    assert paths[0][:2] == paths[1][:2] == paths[2][:2]
    assert [path[-1]["ms"] for path in paths] == [200, 0, 100]


@pytest.mark.parametrize(
    "change",
    [
        {"store": [0, 399]},
        {"outer": [1, 400]},
        {"caller": [0, 1]},
        {"read": [1, 200]},
        {"write": [199, 400]},
        {"write": [300, 390]},
        {"read": [0, True]},
        {"write": []},
        {"reads": 2},
        {"commits": True},
        {"sequence": "WR"},
        {"after": 3},
    ],
)
def test_damaged_capture_cannot_become_a_measurement(rows, change):
    with pytest.raises(ValueError):
        experiment._probe({**rows[5], **change})


def test_invalid_measurements_and_ambiguous_budget(rows):
    total, token, read = experiment._probe(rows[5])
    _, _, other = experiment._probe(rows[5])
    for bad in (other, lambda op: (token, "read", 400), lambda op: (token, op, None), lambda op: None):
        with pytest.raises(ValueError):
            experiment.replay(total, token, bad, ("store", "read"))
    for sequence in ((), ("store", "store"), ("gap",), ("unknown",)):
        with pytest.raises(ValueError):
            experiment.replay(total, token, read, sequence)
    short = review.at_dispatch(total, [("store", 400)], "caller", budget=2)
    assert short["already_short"] and not short["loses_guarantee"] and short["replacement"] is None
    with pytest.raises(ValueError):
        review.at_dispatch(1, [], "caller", budget=True)
    with pytest.raises(ValueError):
        review.at_dispatch(1, [("caller", 1)], "store", budget=1)
    for history in (
        [("store", None)],
        [("store", True)],
        [("gap", 3)],
        [("read", 2.0)],
        [("read", 1), ("read", 1)],
    ):
        with pytest.raises(ValueError):
            review.infer(total, history)


def test_duration_resolution_without_enumerating_each_tick():
    split = review.infer(1_000_000_000, [("store", 1_000_000_000), ("read", 1)])
    assert split["assignments"] == 1_000_000_000 and len(split["causes"]) == 3
    one = review.infer(1, [])
    assert one["assignments"] == 4 and all(len(possible) == 1 for possible in one["causes"])
    assert review.infer(0, [])["causes"] == [[]]


def test_cli_checks_capture_before_writing_and_never_overwrites(rows, monkeypatch, tmp_path, capsys):
    dest = tmp_path / "report.json"
    args = ["--source", str(tmp_path), "--out", str(dest)]
    monkeypatch.setattr(experiment.lab, "capture", lambda _: rows)
    assert experiment.main(args) == 0
    assert json.loads(capsys.readouterr().out)["allow_internal_gap"]["new_resolved"] == 12
    data = dest.read_bytes()
    assert json.loads(data) == experiment.evaluate(rows)
    with pytest.raises(SystemExit):
        experiment.main(args)
    assert dest.read_bytes() == data
    incomplete = rows[:-1]
    monkeypatch.setattr(experiment.lab, "capture", lambda _: incomplete)
    second = tmp_path / "new.json"
    with pytest.raises(SystemExit):
        experiment.main([*args[:-1], str(second)])
    assert not second.exists()
