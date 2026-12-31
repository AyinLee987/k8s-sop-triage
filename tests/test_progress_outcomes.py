from copy import deepcopy

import pytest

from scripts import progress_outcomes as m


@pytest.fixture(scope="module")
def data():
    return m.verified()


def test_direct_positive_and_exclusion():
    ref = {
        "expected": {"frontend": "network"},
        "checklist": [[["frontend"], "primary", "app"]],
    }
    marks = {
        "agreed": [
            ["frontend", kind, stance, 0, 4]
            for kind in ("network", "app")
            for stance in ("assert", "exclude")
        ]
    }
    marks["agreed"].append(["cartservice", "cpu", "assert", 0, 4])
    rows = m.compare(marks, ref)
    assert [x["mismatch"] for x in rows] == [False, True, True, False]
    assert [x["same_positive"] for x in rows] == [False, None, True, None]


def test_no_error_rate_when_no_assertion(data):
    z = data["summary"]
    assert [z[k]["notes"] for k in ("initial", "middle", "last")] == [6, 4, 7]
    assert z["strict"] == z["five"] == z["middle"]
    assert z["strict"]["mention"] == ["FV03", "H01", "H04"]
    assert not z["strict"]["keyword"]
    assert data["duplicates"] == []
    assert not data["advance"]
    assert not z["any"]["missing"] and not z["any"]["assess"]
    assert z["any"]["labels_differ"] == ["FV03", "FV07", "H01"]
    assert not z["any"]["disputed"]
    assert data["cost"]["valid"] == 34
    for row in data["cases"].values():
        for p in row["notes"]:
            assert p["stance"] == (
                [[], []]
                if p["phase"] == "initial"
                else [["observation"], ["observation"]]
            )


def test_later_calls_use_same_pre_message_table(data):
    outcomes = [x for window in data["wire"].values() for x in window["calls"]]
    assert len(outcomes) == 11
    assert sum(x[1] == "not_found" for x in outcomes) == 9
    assert all((status == "not_found") == flag for _, status, flag, _ in outcomes)
    assert [
        case
        for case, row in data["cases"].items()
        for note in row["notes"]
        if note["strict"] and not note["timing"]["max_seconds"]
    ] == ["FV03"]


def test_frozen_scores_are_not_inferred_from_a_checklist(data):
    h03 = data["cases"]["H03"]["source"]
    assert h03["checklist"][0] == [["recommendationservice"], "primary", "network"]
    assert h03["expected"]["recommendationservice"] == "app"
    assert h03["v4"]["causes"][1] == ["没定", "-"]
    assert not data["cases"]["FV07"]["source"]["v4"]["success"]
    assert sum(x["source"]["v4"]["success"] for x in data["cases"].values()) == 4


def test_missing_evidence_is_rejected(data):
    wire = deepcopy(data["wire"])
    wire["FV03/2"]["calls"].pop()
    with pytest.raises(ValueError):
        m.calculate(wire)
