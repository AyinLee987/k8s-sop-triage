from scripts import reversal_result as r


def test_counts_match_the_registered_corpus():
    result = r.verified()
    waves = result["comparison"]
    rows = r.t.verified()
    assert sum(waves["totals"].values()) == len(rows) == 684
    assert waves["totals"]["loss"] == 7
    assert (
        sum(
            rows[j]["last"]["dispatch"] == "hold"
            for j, s in waves["states"].items()
            if s == "loss"
        )
        == 6
    )
    assert waves["levels"]["strict"]["loss"] == ["t002_386_extra"]
    assert not waves["levels"]["both_sent"]["loss"]


def test_keeping_direction_does_not_remove_case_dependence():
    levels = r.h.get(r.DOC)["comparison"]["levels"]
    assert all(
        not levels[k]["edges"]
        for k in (
            "strict",
            "new_send",
            "last_hold",
            "ignore_first_dispatch",
            "ignore_arm",
        )
    )
    loose = levels["ignore_dispatch"]
    assert {x["u"] for x in loose["edges"]} == {"q001"}
    assert len(loose["edges"]) == 6 and loose["size"] == 1
    assert not levels["strict"]["passed"] and not levels["both_sent"]["passed"]
    assert levels["undirected"]["size"] == 3 and levels["undirected"]["passed"] is None
