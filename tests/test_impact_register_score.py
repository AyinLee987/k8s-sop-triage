"""A bad injected value is not an observed selection error."""

import pytest

from scripts import impact_register_score as s


@pytest.mark.parametrize(
    "value,seen,forced,status",
    [
        ("no", "current", "current", "review_current"),
        ("no", "neither", "neither", "review_neither"),
        ("no", "outside", "outside", "aligned"),
        ("yes", "current", "outside", "repair_worked"),
        ("yes", "current", "neither", "repair_insufficient"),
        ("yes", "outside", "outside", "entry_wrong_downstream_ok"),
        ("yes", "current", "missing", "repair_missing"),
        ("unclear", "missing", "outside", "entry_unclear"),
        ("missing", "missing", "outside", "entry_missing"),
    ],
)
def test_intervention_status(value, seen, forced, status):
    assert s.assess(value, seen, forced, "outside", "no") == status


def synthetic():
    _, one, two = s.designs()
    entries = {
        j: {"issue": "", "marks": {"value": s.intended(k), "explicit": True}}
        for j, (k, _, _) in one.items()
    }
    items = [x for pairs in s.prior.before.groups().values() for x in pairs]
    trials = {}
    for j, (slot, arm, _) in two.items():
        k, _ = slot.rsplit("_", 1)
        hit = ["cause", 1, 3]
        marks = [
            [i, [], hit] if arm == "no" else [i, hit, []]
            for i in sorted(n for name, n in items if name == k)
        ]
        trials[j] = {"issue": "", "marks": {"evidence": marks}}
    return {"entry": entries, "review": trials}


def test_repeated_tickets_do_not_multiply_first_stage_accuracy():
    panels = synthetic()
    data = s.score(panels)
    assert data["entry"] == {"correct": 18, "explicit": 18}
    for key, n in (("FL09", 8), ("FV08", 3)):
        g = data["groups"][key]
        assert len(g["natural"]["pair"]["both"]) == n
        assert g["natural"] == g["correct"]
        assert not g["plain"]["pair"]["both"] and not g["flipped"]["pair"]["both"]
        assert data["attribution"][key]["old"]["steps"] == {"aligned": n * 2}


def test_no_use_of_reference_for_missing_entries():
    p = synthetic()
    _, one, _ = s.designs()
    for j, (k, _, r) in one.items():
        if k == "FL09_old":
            p["entry"][j] = (
                {"marks": None, "issue": "events"}
                if r == 1
                else {"marks": {"value": "yes", "explicit": False}, "issue": ""}
            )
    data = s.score(p)
    assert data["entry"] == {
        "correct": 16,
        "explicit": 16,
        "missing": 1,
        "wrong": 1,
        "unanchored": 1,
    }
    assert data["attribution"]["FL09"]["old"]["steps"] == {
        "entry_missing": 8,
        "repair_worked": 8,
    }
    assert not data["groups"]["FL09"]["natural"]["pair"]["both"]
    assert len(data["groups"]["FL09"]["correct"]["pair"]["both"]) == 8


def test_actual_registration_versus_flipped_setting():
    d = s.check()
    a = d["score"]
    assert a["entry"] == {"correct": 18, "explicit": 18}
    assert a["issues"]["review"] == {"": 161, "events": 1}
    assert (
        d["usage"]["selected"]["n"] == 54 and d["usage"]["selected"]["reconnects"] == 0
    )
    for k, n, passed in (("FV08", 3, 2), ("FL09", 8, 4)):
        group = a["groups"][k]
        assert group["natural"] == group["correct"]
        assert len(group["natural"]["pair"]["both"]) == passed
        assert len(group["flipped"]["old"]["both"]["current"]) == n
        assert (
            not group["plain"]["pair"]["both"] and not group["flipped"]["pair"]["both"]
        )
        assert a["attribution"][k]["added"]["steps"] == {"aligned": 2 * n}
    assert len(a["groups"]["keep"]["natural"]["old"]["both"]["current"]) == 3
    assert len(a["groups"]["move"]["natural"]["old"]["both"]["outside"]) == 2
