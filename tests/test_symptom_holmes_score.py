"""Separate ordinal correction from uncorrected decisions and original reports."""

import pytest

from scripts import symptom_holmes_score as x


def blank():
    slots = x.hm.eligible()
    return {
        k: {
            "usage": [10, 3, 2],
            "issue": "",
            "marks": {
                "shifted": False,
                "move": [],
                "quotes": [[i, [0, 6], [2, 9], "current", "target"] for i in slots[s]]
                if a == "C"
                else [],
            },
        }
        for k, (s, a, _) in x.hm.design().items()
    }


def test_invalid_and_repaired_actions_have_separate_denominators():
    rows = blank()
    for k, (s, a, rep) in x.hm.design().items():
        if a == "C" and s == "FL04-r2":
            if rep == 1:
                rows[k]["marks"].update(shifted=True, move=[2])
            else:
                rows[k].update(issue="events", usage=None, marks=None)
        if a == "B" and rep == 1 and s == "FL08-r3":
            rows[k]["marks"]["move"] = [2]
    out = x.summarize(rows)
    formal = out["outcomes"]["formal"]
    assert formal["C1"]["real"] == {"invalid": 1}
    assert formal["Q1"]["real"] == {"kept": 1}
    assert formal["C2"] == formal["Q2"]
    assert formal["Q2"]["real"] == {"invalid": 1}
    assert out["outcomes"]["pilot"]["B1"]["lost"] == ["12"]
    assert out["cost"]["C"]["valid"] == 29
    assert len(out["shifted"]) == 1


def test_uncorrected_arms_cannot_shift():
    rows = blank()
    key = next(k for k, (_, a, _) in x.hm.design().items() if a == "B")
    rows[key]["marks"]["shifted"] = True
    with pytest.raises(ValueError):
        x.decisions(rows)


def test_public_summary():
    assert x.check() == x.summarize(x.h.get(x.DOC))
