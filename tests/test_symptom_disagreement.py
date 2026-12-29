"""Disagreement can identify a contested action without identifying the better reviewer."""

from scripts import symptom_disagreement as d


def test_absent_response_is_not_consensus():
    assert d.flag(None, [], [2], "cross") == ("first_missing", [])
    assert d.flag([], None, [2], "repeat") == ("peer_missing", [])
    assert d.flag([2], None, [2, 3], "all") == ("ok", [2, 3])
    assert d.flag([2], [3], [2, 3], "cross") == ("ok", [2, 3])


def test_known_errors_and_unresolved_disputes_have_separate_costs():
    row = {"B1": [2, 3], "B2": [2, 3], "Q1": [], "Q2": []}
    params = ({"s"}, {"s": [2, 3, 4]}, {"s": row}, {("s", 2): False, ("s", 4): True})
    b = d.evaluate(*params, "B", 1, "cross")
    q = d.evaluate(*params, "Q", 1, "cross")
    assert (
        b["errors"] == 2 and b["caught"] == 1 and b["missed_withdrawals"] == [("s", 4)]
    )
    assert b["queue"] == q["queue"] == [("s", 2), ("s", 3)]
    assert q["caught"] == 0 and q["unnecessary"] == 1 and q["unknown"] == 1


def test_repeating_brief_prompt_cannot_reveal_systematic_errors():
    results = d.summarize()
    for rep in ("1", "2"):
        left = [v["B" + rep] for v in results.values()]
        assert sum(x["off"]["errors"] for x in left) == 7
        assert sum(x["repeat"]["caught"] for x in left) == 0
        assert sum(x["cross"]["caught"] for x in left) == 6
        assert sum(x["all"]["flagged"] for x in left) == 43
        assert results["pilot"]["Q" + rep]["cross"]["missed_losses"] == [("FL08-r3", 2)]
        for mode in ("cross", "off", "repeat", "all"):
            for row in left:
                v = row[mode]
                assert v["flagged"] == v["caught"] + v["unnecessary"] + v["unknown"]
                assert v["errors"] == v["caught"] + len(v["missed_losses"]) + len(
                    v["missed_withdrawals"]
                )
