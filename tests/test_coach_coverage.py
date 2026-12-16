"""Within-question comparisons of invented counters and labels. No investigations are loaded."""

import json
from copy import deepcopy

import pytest

from scripts import coach_coverage

_SIGNALS = ("hint", "preview", "multiple_decisions", "early_preview")


def _screen(hints=0, previews=0, decisions=0, early=0, *, ready=True):
    return {
        "ready": ready,
        "hints": hints,
        "previews": previews,
        "decisions": decisions,
        "early_previews": early,
    }


def _inputs(*questions):
    screens, labels = {}, {}
    for number, runs in enumerate(questions, 1):
        for repeat, (passed, screen) in enumerate(runs, 1):
            name = f"FL{number:02d}-r{repeat}.json"
            screens[name] = screen.copy()
            # A run may identify all target causes and still fail due to an extra claim.
            labels[name] = {"passed": passed, "extra": not passed, "fates": ["找到"]}
    return screens, labels


def _counts(*, failed=0, passed=0, both=0, neither=0, unavailable=0):
    return {
        "failed_only": failed,
        "passed_only": passed,
        "both": both,
        "neither": neither,
        "unavailable": unavailable,
    }


def test_three_repeats_compare_all_opposite_outcomes_without_crossing_question_boundaries():
    screens, labels = _inputs(
        # Three hints arrive together at the final decision. Neither preview is early.
        [(False, _screen(3, 2, 1)), (True, _screen(2, 0, 2)), (True, _screen())],
        # Reverse the majority. This time there is an early preview on each side.
        [(True, _screen(2, 2, 2, 1)), (False, _screen(1, 1, 1, 1)), (False, _screen())],
    )
    before = deepcopy((screens, labels))
    result = coach_coverage.summarize(screens, labels)
    assert (screens, labels) == before
    assert (result["runs"], result["questions"], result["mixed_questions"]) == (6, 2, 2)
    assert result["pairs"] == {
        "hint": _counts(failed=1, passed=1, both=2),
        "preview": _counts(failed=2, passed=1, both=1),
        "multiple_decisions": _counts(passed=3, neither=1),
        "early_preview": _counts(passed=1, both=1, neither=2),
    }
    assert result == coach_coverage.summarize(dict(reversed(screens.items())), labels)
    assert result == coach_coverage.summarize(screens, dict(reversed(labels.items())))


def test_no_run_identity_or_private_payload_in_aggregate():
    screens, labels = _one()
    for key in screens:
        screens[key]["detail"] = "private-query-sentinel"
        labels[key]["reason"] = "private-grade-sentinel"
    result = coach_coverage.summarize(screens, labels)
    text = json.dumps(result, ensure_ascii=False, allow_nan=False)
    assert all(token not in text for token in ("FL01", "private-query-sentinel", "private-grade-sentinel"))


def test_all_pass_and_all_fail_questions_have_no_pairs_even_in_combination():
    yes, no = _screen(2, 2, 2, 1), _screen()
    inputs = _inputs(
        [(True, yes), (True, no), (True, yes)],
        [(False, no), (False, yes), (False, no)],
    )
    result = coach_coverage.summarize(*inputs)
    assert (result["runs"], result["questions"], result["mixed_questions"]) == (6, 2, 0)
    assert result["pairs"] == {name: _counts() for name in _SIGNALS}


def test_unavailable_on_either_side_is_counted_once_per_affected_pair():
    unknown, yes = _screen(ready=False), _screen(2, 2, 2, 1)
    inputs = _inputs(
        [(True, unknown), (False, yes), (True, _screen())],
        [(False, unknown), (True, yes), (False, yes)],
        [(False, unknown), (True, unknown), (True, unknown)],
    )
    result = coach_coverage.summarize(*inputs)
    assert (result["runs"], result["questions"], result["mixed_questions"]) == (9, 3, 3)
    assert result["pairs"] == {name: _counts(failed=1, both=1, unavailable=4) for name in _SIGNALS}


def _one():
    return _inputs([(True, _screen()), (False, _screen()), (True, _screen())])


@pytest.mark.parametrize("repeat", [1, 2, 3])
def test_identical_key_sets_cannot_hide_a_missing_repeat(repeat):
    screens, labels = _one()
    for mapping in (screens, labels):
        del mapping[f"FL01-r{repeat}.json"]
    with pytest.raises(ValueError):
        coach_coverage.summarize(screens, labels)


@pytest.mark.parametrize(
    "replacement",
    [
        "FL1-r1.json",  # alternative spelling of the first repeat
        "FL01-r01.json",
        "FL01-r0.json",
        "FL01-r4.json",
        "FL01-r3.json.bak",
        "folder/FL01-r3.json",
        "FL02-r3.json",  # three records in total, split across two incomplete questions
    ],
)
def test_reject_malformed_or_duplicate_repeat_even_with_three_matching_records(replacement):
    screens, labels = _one()
    for mapping in (screens, labels):
        mapping[replacement] = mapping.pop("FL01-r3.json")
    with pytest.raises(ValueError):
        coach_coverage.summarize(screens, labels)


@pytest.mark.parametrize("damage", ["missing", "extra", "mismatched", "no_passed"])
def test_label_join_requires_identical_keys_and_an_explicit_verdict(damage):
    screens, labels = _one()
    name = "FL01-r1.json"
    if damage == "missing":
        del labels[name]
    elif damage == "extra":
        labels["FL02-r1.json"] = labels[name]
    elif damage == "mismatched":
        labels["FL02-r1.json"] = labels.pop(name)
    else:
        del labels[name]["passed"]
    with pytest.raises(ValueError):
        coach_coverage.summarize(screens, labels)


@pytest.mark.parametrize("invalid", [None, 0, 1, "false", [], {}])
def test_invalid_verdict_is_never_coerced_even_when_screen_is_unavailable(invalid):
    screens, labels = _one()
    screens["FL01-r2.json"] = _screen(ready=False)
    labels["FL01-r2.json"]["passed"] = invalid
    with pytest.raises(ValueError):
        coach_coverage.summarize(screens, labels)
