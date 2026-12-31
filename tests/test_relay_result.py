from scripts import relay_result as r


def test_no_recovery_credit_for_half_missing_sets():
    first = {"k": ["x", "y"]}
    truth = {"k": ["y"]}
    last = {
        "k": {"A1": None, "A2": ["x"], "B1": [], "B2": ["y"], "C1": ["y"], "C2": ["y"]}
    }
    found = r.overlap(first, last, truth)
    assert found["extra"]["A"]["invalid"] == [["k", "x"]]
    assert found["extra"]["B"]["undecided"] == [["k", "x"]]
    assert found["extra"]["C"]["neither"] == [["k", "x"]]
    assert found["true"]["B"]["once"] == [["k", "y"]]
    assert found["true"]["C"]["twice"] == [["k", "y"]]


def test_published_comparison_and_early_accounting():
    item = r.verified()
    q = item["comparison"]
    assert item["usage"]["calls"] == 252
    for arm, m in q["arms"].items():
        bad = item["presence"]["initial"]["extra"]
        assert bad["named"] == q["early"]["extra"]
        assert len(bad[arm]["twice"]) == m["persistent"]
        assert len(bad[arm]["neither"]) == m["cleared"]
        assert sum(map(len, bad[arm].values())) == bad["named"]
        assert m["persistent"] + m["new"] <= m["extra"]
        assert m["exact"] <= min(q["runs"][arm + i]["exact"] for i in "12")
