"""Control extra selections among remaining repetitions without looking at other questions."""

from copy import deepcopy
from itertools import product

import pytest

from scripts import decision_monitor_value as study


def _rows(*groups):
    screens = {}
    labels = {}
    for q, items in enumerate(groups):
        for r, flags in enumerate(items, 1):
            name = f"q{q}-r{r}.json"
            screens[name] = {
                "tools": "T" in flags,
                "answer": "A" in flags,
                "monitor": "M" in flags,
                "total_tokens": r,
            }
            labels[name] = {"passed": "F" not in flags}
    return screens, labels


def test_keep_every_base_case_fixed_even_if_an_alternative_would_have_more_failures():
    screens, labels = _rows(["TF", "AMF", "M"], ["T", "M", "F"], ["AF", "TF", "A"])
    saved = deepcopy((screens, labels))
    report = study.summarize(screens, labels)
    assert (screens, labels) == saved
    counts = report["counts"]
    assert counts["base"] == {"runs": 6, "failed": 4, "passed": 2, "questions": 3}
    assert counts["monitor"] == {"runs": 3, "failed": 1, "passed": 2, "questions": 2}
    assert counts["monitor_extra"] == {"runs": 2, "failed": 0, "passed": 2, "questions": 2}
    assert counts["combined"] == {"runs": 8, "failed": 4, "passed": 4, "questions": 3}
    assert report["fixed_base_additions"] == {
        "plans": 2,
        "by_failures": {"0": 1, "1": 1},
        "at_least": 2,
        "within_tokens": 1,
        "both": 1,
    }
    assert "q0-r1" not in repr(report)


def test_overlap_is_deduplicated_for_every_category_combination_on_triplets():
    for rows in product(["", "T", "M", "A", "AM", "MT", "AT", "AMT"], repeat=3):
        screens, labels = _rows(rows)
        report = study.summarize(screens, labels)
        counts = report["counts"]
        assert counts["monitor_extra"]["runs"] == rows.count("M")
        assert counts["combined"]["runs"] == 3 - rows.count("")
        assert counts["base"]["runs"] + counts["monitor_extra"]["runs"] == counts["combined"]["runs"]
        assert counts["quiet"]["runs"] == rows.count("")
        assert report["fixed_base_additions"]["at_least"] == report["fixed_base_additions"]["plans"]


def test_represent_all_ties_and_retain_the_original_selection():
    screens, labels = _rows(*([["MF", "F", ""]] * 8))
    for row in screens.values():
        row["total_tokens"] = 100
    report = study.summarize(screens, labels)["fixed_base_additions"]
    assert report["plans"] == report["within_tokens"] == 3**8
    assert report["at_least"] == report["both"] == report["by_failures"]["8"] == 2**8


@pytest.mark.parametrize("invalid", ["missing", "passed", "bool", "malformed", "identity", "repeat"])
def test_inconsistent_cohort_or_nonnumeric_fields_abort(invalid):
    screens, labels = _rows(["M", "A", "TF"])
    name = next(iter(screens))
    if invalid == "missing":
        del screens[name]
        del labels[name]
    elif invalid == "passed":
        labels[name]["passed"] = 1
    elif invalid == "bool":
        screens[name]["monitor"] = 1
    elif invalid == "malformed":
        screens[name]["total_tokens"] = False
    elif invalid == "identity":
        del labels[name]
    else:
        screens["q0-r4.json"] = screens.pop(name)
        labels["q0-r4.json"] = labels.pop(name)
    with pytest.raises(ValueError):
        study.summarize(screens, labels)


def test_all_signals_frozen_before_verified_label_join(monkeypatch):
    screens, labels = _rows(["MF", "A", "T"])
    order = []

    def freeze(callback):
        assert callback is study._freeze
        order.append("screens")
        return screens, {n: "digest" for n in screens}

    def checked(rows, digests, *, verify_snapshot):
        assert verify_snapshot and rows == screens and rows.keys() == digests.keys() and order == ["screens"]
        order.append("labels")
        return labels, {"usage_checked": 3}

    monkeypatch.setattr(study.dispatch_coverage, "_screens", freeze)
    monkeypatch.setattr(study.review_queue_audit, "checked_grades", checked)
    assert study.collect()["counts"]["monitor_extra"]["failed"] == 1
    assert order == ["screens", "labels"]
