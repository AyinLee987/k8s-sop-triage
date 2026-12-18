"""Synthetic review slots, including equal-score and repeated-failure cases."""

from copy import deepcopy

import pytest

from scripts import decision_review_slots as slots


def _row(turns, tokens, *signals):
    first = dict.fromkeys(slots.decision_coverage._PROFILES)
    for key in signals:
        first[key] = turns if key == "answer_preview" else 1
    return {
        "turns": turns,
        "total_tokens": tokens,
        "first": first,
        "alerts": {k: int(t is not None) for k, t in first.items()},
    }


@pytest.fixture
def cohort():
    screens = dict(
        zip(
            [f"{q}-r{i}.json" for q in ("A", "B") for i in (1, 2, 3)],
            [
                _row(8, 16, "tool_preview"),
                _row(3, 1, "tool_preview", "isolated_fields"),
                _row(4, 3, "answer_preview"),
                _row(5, 4, "tool_preview"),
                _row(2, 6, "tool_preview"),
                _row(6, 3),
            ],
            strict=True,
        )
    )
    labels = {n: {"passed": i in (0, 1, 4)} for i, n in enumerate(screens)}
    return screens, labels


def test_keep_all_ties_and_distinguish_hit_ceiling_from_failed_runs(cohort):
    screens, labels = cohort
    before = deepcopy(cohort)
    plans = slots.freeze(screens)
    assert plans["draft"] == (("A-r3.json",), ("B-r1.json", "B-r2.json"))
    assert plans["draft_short"] == (("A-r3.json",), ("B-r2.json",))
    results = slots.summarize(screens, plans, labels)
    assert results["capacity"] == results["ceiling"] == 2 and results["failures"] == 3
    p = results["profiles"]
    assert p["draft"] == {
        "tied_questions": 1,
        "plans": 2,
        "min": 1,
        "max": 2,
        "failed_sum": 3,
        "mean_failed": 1.5,
        "mean_turns": 7.5,
    }
    assert p["uniform"]["plans"] == 9 and p["uniform"]["mean_failed"] == 1
    assert p["tokens"]["mean_failed"] == 0 and p["longest"]["mean_failed"] == 1
    reverse = dict(reversed(list(screens.items())))
    assert results == slots.summarize(reverse, slots.freeze(reverse), labels)
    assert before == cohort


def test_freeze_before_opening_verified_grades(monkeypatch, cohort):
    screens, labels = cohort
    steps = []
    freeze = slots.freeze

    def record(rows):
        steps.append("freeze")
        return freeze(rows)

    def check(rows, digests, *, verify_snapshot):
        assert verify_snapshot and digests == {"synthetic": 1} and rows is screens
        steps.append("checked")
        return labels, {"verified": True}

    monkeypatch.setattr(slots.dispatch_coverage, "_screens", lambda callback: (screens, {"synthetic": 1}))
    monkeypatch.setattr(slots, "freeze", record)
    monkeypatch.setattr(slots.review_queue_audit, "checked_grades", check)
    result = slots.collect()
    assert steps == ["freeze", "checked"] and result["verified"] and result["historical_edits_executed"] == 0
    assert ".json" not in str(result)


@pytest.mark.parametrize(
    "key,value", [("turns", True), ("turns", 0), ("total_tokens", -1), ("passed", True), ("text", "unused")]
)
def test_reject_labels_and_invalid_costs(cohort, key, value):
    screens, _ = cohort
    screens["A-r1.json"][key] = value
    with pytest.raises(ValueError):
        slots.freeze(screens)


@pytest.mark.parametrize(
    "bad", ["missing", "suffix", "answer", "isolated", "count", "duplicate", "cross", "label"]
)
def test_malformed_inputs_are_not_compared(cohort, bad):
    screens, labels = cohort
    plans = slots.freeze(screens)
    if bad == "missing":
        del screens["A-r1.json"]
    if bad == "suffix":
        screens["A-r4.json"] = screens.pop("A-r1.json")
    if bad == "answer":
        screens["A-r3.json"]["first"]["answer_preview"] = 1
    if bad == "isolated":
        screens["A-r1.json"] = _row(12, 8, "isolated_fields")
    if bad == "count":
        screens["B-r3.json"]["alerts"]["tool_preview"] = 2
    if bad == "duplicate":
        plans["tokens"] = (("A-r1.json", "A-r1.json"), ("B-r1.json",))
    if bad == "cross":
        plans["tokens"] = (("B-r1.json",), ("A-r1.json",))
    if bad == "label":
        labels["A-r1.json"]["passed"] = 1
    with pytest.raises(ValueError):
        if bad in {"duplicate", "cross", "label"}:
            slots.summarize(screens, plans, labels)
        else:
            slots.freeze(screens)
