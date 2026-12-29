"""Preserve disagreement and missing reads, separate claims from mere observations."""

import pytest

from scripts import history_progress_score as sc


def test_no_claim_on_disagreement():
    a = {"ad": ["M", 1, 3]}
    b = {"ad": ["O", 1, 3]}
    assert sc.consensus([a, None], "ad") == "missing"
    assert sc.consensus([a, b], "ad") == "conflict"
    assert sc.consensus([b, b], "ad") == "O"
    notes = [{"ad": x, "after": 0} for x in ["O", "H", "Y", "X", "F"]]
    assert sc.claims(notes, "ad") == {
        "first": None,
        "next_query": False,
        "later_denial": None,
    }


def test_only_later_denial():
    notes = [{"ad": "Y"}, {"ad": "M", "after": 2}]
    assert sc.claims(notes, "ad") == {
        "first": 2,
        "next_query": True,
        "later_denial": False,
    }
    notes.append({"ad": "Y"})
    assert sc.claims(notes, "ad")["later_denial"]


def test_reject_public_quote():
    bad = {"service": ["N"], "ad": ["O", "test"], "card": ["N"]}
    with pytest.raises(ValueError):
        sc.valid(bad)


def test_real_progress_messages():
    out = sc.check()
    assert out["cost"]["valid"] == 66 and out["cost"]["events"] == 2
    assert out["counts"]["service"] == {"N": 31, "Y": 1, "missing": 2}
    assert (
        out["notes"]["P002"][3]["service"] == "Y"
        and out["notes"]["P002"][3]["after"] == 0
    )
    assert out["notes"]["N002"][2]["ad"] == "O"
    assert not any(
        v["first"] for entry in out["claims"].values() for v in entry.values()
    )
    assert (
        sum(
            sum(bool(v["before"] and v["after"]) for v in notes)
            for notes in out["notes"].values()
        )
        == 11
    )
