"""Score valid observations and pin budget ceilings."""

import pytest

from scripts import monitor_restore_score as s


def test_roster_and_hard_ceiling():
    archive = s.trial.archive()
    counts = {a: 0 for a in s.RULES}
    changed = 0
    for case in archive.values():
        states = case["states"]
        if states[0][1:] == states[-1][1:]:
            continue
        changed += 1
        for a, b in s.rules(case).items():
            if a != "full":
                assert b.bit_count() <= 2
            counts[a] += s.describe(case, b, None, simulated=True)["exact"]
    assert changed == 9
    assert counts == {
        "skip": 0,
        "latest": 2,
        "last_two": 4,
        "large": 6,
        "small": 4,
        "best_two": 7,
        "full": 9,
    }


def test_guessing_the_hidden_values_cannot_fix_unrecovered_evidence():
    case = s.trial.archive()["FL03-r3"]
    grade = s.describe(case, 0, [303, 42, 42, True])
    assert not any(grade[k] for k in ("exact", "current", "equal", "alert_returned"))
    picked = s.mask_of([2, 4])
    assert case["states"][picked] == [140, 42, 42]
    assert s.describe(case, picked, [140, 42, 42, True])["exact"]
    assert not s.describe(case, picked, [303, 42, 42, True])["exact"]
    assert not s.describe(case, picked, [140, 42, 42, False])["exact"]


def test_both_bounds_matter_even_with_an_alert():
    case = s.trial.archive()["FL02-r1"]
    assert case["states"][0] == [30, 9, 7]
    grade = s.describe(case, 0, [30, 9, 7, True])
    assert grade["current"] and not grade["exact"]
    assert s.best(case) == 3


def test_repeats_and_unavailable_pages():
    case = s.trial.archive()["FL03-r3"]
    c = {"attempt": 1, "issued": 4, "ok": True, "start": 1, "end": 2, "batch": 0}
    row = {
        "calls": [c, dict(c, attempt=2, start=4, end=5)],
        "answer": [1, 0, 0, False],
        "issue": "",
    }
    assert s.picked(case, row) == 8
    row["calls"][1]["issued"] = 6
    with pytest.raises(ValueError):
        s.picked(case, row)
    row["calls"][1]["ok"] = False
    assert s.picked(case, row) == 8


@pytest.mark.parametrize("value", [True, -1, "1", 1.0])
def test_integer_response_contract(value):
    with pytest.raises(ValueError):
        s.trial.checked_answer(
            {"verified": 32, "count_min": value, "rank_min": 1, "check_scope": True}
        )


def test_verified_paired_release_and_limits():
    rows = s.h.get(s.DOC)
    assert s.h.digest(rows) == s.DIGEST
    report = s.summarize(rows)
    assert report["usage"]["completed"] == 48
    for group, read, cost in [("N", 37, 280997), ("G", 15, 106411)]:
        records = report["groups"][group]
        assert sum(v["calls"] for v in records.values()) == read
        assert sum(v["cost"] for v in records.values()) == cost
        assert sum(v["current"] for v in records.values()) == 24
        assert records["damaged"]["exact"] == 7
        assert records["damaged"]["alert_returned"] == 3
        assert records["unchanged"]["exact"] == 15
    for case, rec in report["details"].items():
        assert rec["N"]["exact"] == rec["G"]["exact"] == rec["reachable"]
        assert rec["N"]["pages"] == min(2, len(s.trial.archive()[case]["pages"]))
    assert not report["groups"]["G"]["unchanged"]["calls"]
    assert report["details"]["FL03-r2"]["N"]["loss"] > 0
    assert report["details"]["FL03-r3"]["N"]["issued"] == [24, 27]
