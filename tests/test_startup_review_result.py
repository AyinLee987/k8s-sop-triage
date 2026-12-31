from scripts import startup_review_result as r


def test_blinded_control():
    data, cost = r.payload()
    assert cost["total"] == 168
    assert len(data["pages"]) == 48 and len(data["answers"]) == 42
    details = r.details(data)
    assert set(details["different_from_last"]) == {
        "u023M",
        "u023T",
        "u026M",
        "u028M",
        "q001Q",
        "q058Q",
    }
    assert details["swap_same_as_last"] == []
    for pair, changes in details["changes"].items():
        for name in ("pick", "wrong", "approve"):
            assert all(
                data["answers"][k][pair[0]][name] != data["answers"][k][pair[1]][name]
                for k in changes[name]
            )


def test_review_results():
    scores = r.verified()["score"]
    assert scores["U"]["cohort"]["all_wrong_cases"] == ["u023", "u026", "u028"]
    assert len(scores["U"]["arms"]["R"]["fixed"]) == 4
    assert scores["Q"]["cohort"]["real_wrong"] == ["q058Q"]
    assert scores["Q"]["cohort"]["hold"] == ["q001Q"]


def test_no_public_explanations():
    text = r.render()
    assert r.t.DOC.with_suffix(".html").read_text(encoding="utf8") == text
    assert '"evidence":' not in text
