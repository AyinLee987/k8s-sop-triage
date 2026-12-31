from scripts import method_predictions as p


def test_missing_packet_preserves_abstention_and_denominator():
    x = p.project({"u001": None})
    assert x["quality"] == {
        "complete": 0,
        "missing": 1,
        "pairs": 0,
        "eligible": 0,
        "any_gap": 0,
    }
    assert x["predictions"]["u001"]["service"] is None
    assert not any(x["predictions"]["u001"]["veto"].values())


def test_frozen_sources_are_independent_of_label_scoring():
    data = p.verified()
    assert len(data["new"]["predictions"]) == 30
    old = data["old"]["predictions"]
    assert len(old) == 90 and sum(r["service"] is not None for r in old.values()) == 42
    for x in (data["old"], data["new"]):
        for r in x["predictions"].values():
            w = r["veto"]
            assert not w["same"] or w["exists"] and w["any"] and w["low"]
            assert not w["high"] or w["same"]
            assert not w["same"] or r["opportunity"] == "other"
            assert not any(k in r for k in ("fault", "target", "truth"))
