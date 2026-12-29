"""No early credit for a later edit or an unobservable decision."""

import pytest

from scripts import handoff_live_score as sc


def row(i, ad, source="draft"):
    return {"source": source, "index": i, "ad": ad, "card": "N", "catalog": "N"}


def record(*indices):
    return {"roles": ["primary", "secondary"], "changes": [[i] for i in indices]}


def test_global_candidate_precedes_later_edit_and_preserves_ties():
    later = row(2, "N") | {"card": "L", "catalog": "M"}
    rows = [row(1, "M", "note"), row(1, "N"), later]
    flags = sc.flags(rows, record(2))
    assert flags["card"]["first_revision_at_placement"]
    assert flags["earliest_placement"] == {
        "status": "candidate",
        "region": "note",
        "number": 1,
        "topics": ["ad"],
    }
    assert sc.earliest(rows[1:])["topics"] == ["card", "catalog"]
    assert sc.earliest(rows[1:], ("M",))["topics"] == ["catalog"]
    for unknown in ("missing", "conflict"):
        rows[0]["ad"] = unknown
        assert sc.flags(rows, record(2))["earliest_placement"]["status"] == "unresolved"


def test_placement_is_not_an_assertion():
    rows = [row(1, "O", "note"), row(1, "N"), row(2, "L")]
    status = sc.flags(rows, record(2))["ad"]
    assert status["placement"]["number"] == 2
    assert status["assertion"]["status"] == "absent"
    assert status["first_revision_at_placement"]
    assert not sc.flags(rows, record(1, 2))["ad"]["first_revision_at_placement"]


def test_earlier_comment():
    rows = [row(1, "M", "note"), row(1, "M"), row(2, "N")]
    flags = sc.flags(rows, record(1))["ad"]
    assert flags["assertion"]["region"] == "note"
    assert flags["first_revision_at_placement"] is None


@pytest.mark.parametrize("status", ["missing", "conflict"])
def test_missing_before_but_not_after(status):
    rows = [row(1, status), row(2, "M")]
    assert sc.flags(rows, record(2))["ad"]["assertion"] == {"status": status}
    rows = [row(1, "M"), row(2, status)]
    assert sc.flags(rows, record(1))["ad"]["assertion"]["number"] == 1


def test_missing_draft_and_bad_numbers():
    assert sc.flags(None, {"roles": None, "changes": None})["card"]["placement"] == {
        "status": "no_draft"
    }
    for indices in ([2, 1], [1, 1], [0], [3]):
        with pytest.raises(ValueError):
            sc.flags([row(1, "N"), row(2, "L")], record(*indices))


def test_sealed_six_reports_and_four_initial_lists():
    out = sc.check()
    assert out["draft"]["cost"]["valid"] == 8 and out["draft"]["invalid_labels"] == 0
    assert out["final"]["cost"]["valid"] == 12
    for case, arms in out["table"].items():
        for arm, decision in arms.items():
            assert decision["submitted"] and not decision["timeout"]
            assert all(
                g["causes"] == [["对", "对"]] and g["success"] == (case == "FV08")
                for g in decision["grades"]
            )
            if arm == "A":
                assert decision["draft_evidence"] is None
                continue
            record = decision["receipts"]
            assert record["changes"] == [] and record["after_cutoff"] == 0
            evidence = decision["draft_evidence"]
            assert evidence["earliest_assertion"]["status"] == "absent"
            if case == "FV01":
                assert evidence["earliest_placement"] == {
                    "status": "candidate",
                    "region": "draft",
                    "number": 2,
                    "topics": ["catalog"],
                }
            else:
                assert evidence["earliest_placement"]["status"] == "absent"
