"""A graded service does not prove that a particular secondary item was right."""

from scripts import summary_transfer as s


def entry(text):
    return {
        "causes": [
            {"target": "frontend", "position": "对", "mechanism": "对", "quote": text}
        ]
    }


def report(others=None, summary="only one"):
    roots = [{"object": "frontend", "cause": "changed cpu", "role": "secondary"}]
    data = s.h.encode({"root_causes": roots + (others or []), "explanation": summary})
    return f"report\n```json\n{data}\n```"


def test_individual_and_quote_bound():
    item = entry("changed cpu")
    data = s.assess(report(), "FL04", [item, entry("only one")])
    assert data["secondary"][0]["located"] == [True, False]
    summary = s.analyze({"t": data})
    assert summary["states"] == {"matched": 1}
    assert summary["strict"] == 0
    assert summary["misses"] == [[["t", 1]], [["t", 1]]]
    data = s.assess(report(summary="前端"), "FL04", [item, item])
    assert s.analyze({"t": data})["strict_covered"] == [0, 1]


def test_multiple_sources_or_roles():
    other = {"role": "primary", "object": "frontend", "cause": "same object"}
    item = entry("changed cpu")
    data = s.assess(report([other]), "FL04", [item, item])
    assert data["secondary"][0]["state"] == "duplicated"
    assert not s.inside("abcabc", (2, 6), "abc")
    assert not s.inside("abc", None, "abc")
    no = s.assess(report(), "FL04", [None, item])
    assert no["secondary"][0]["state"] == "missing"


def test_same_report_has_other_trigger():
    sample = {
        "status": "complete",
        "secondary": [
            {"clue": "none", "item": 2, "state": "matched", "located": [True, True]},
            {"clue": "alias", "item": 3, "state": "non_target"},
        ],
    }
    summary = s.analyze({"t": sample})
    assert summary["joint"] == [0, 1] and summary["covered"] == [0, 0]
    assert summary["strict"] == 1 and summary["strict_covered"] == [0, 0]


def test_locked_transfer_is_one_positive_service():
    obj = s.check()
    earlier = obj["score"]["previous"]
    assert earlier["states"] == {"non_target": 3}
    study = obj["score"]["workorders"]
    assert study["states"] == {"matched": 23, "duplicated": 1, "non_target": 8}
    assert study["strict_covered"] == study["covered"] == study["joint"] == [0, 23]
    assert {
        r["meta"][0]
        for r in obj["rows"]["new"].values()
        if any(i["state"] == "matched" for i in r["secondary"])
    } == {"FL04"}
