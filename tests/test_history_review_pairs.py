import pytest

from scripts import history_review_pairs as pairs


def test_service_boundaries_and_no_evidence_dependency():
    a = {"phenomenon": "MYcartserviceX", "quote": "cartservice at 15:34:04"}
    b = {"phenomenon": "cartservice", "quote": "15:34:04"}
    assert pairs.signals([a, b]) == [False, True]
    a["phenomenon"] = "CARTSERVICE 的一次故障"
    a["quote"] = "15:34:05"
    assert pairs.signals([a, b]) == [True, False]
    assert not pairs.decisions(False, True, True)["linked"]


def test_mixed_cross_segment_pairs_do_not_transfer():
    data = pairs.read()
    for run in data["192"]:
        assert run["sections"]["correct"] == 3 and run["sections"]["wrong"] == 0
    a, b = data["196"]
    for run in (a, b):
        assert run["linked"]["shown"] == 14
        assert run["linked"]["unsure"] == 1
    assert a["linked"]["wrong"] == 2
    assert b["linked"]["wrong"] == 0


def test_repeated_cell_or_overridden_match_type_is_rejected():
    rows = pairs.h.get(pairs.ROOT / "REVIEW_PAIRS.json")
    rows["01"][4] = 1
    with pytest.raises(ValueError):
        pairs.summarize(rows)
    rows["01"] = rows["02"]
    with pytest.raises(ValueError):
        pairs.summarize(rows)
