from scripts import first_alert_result as r


def test_agreement():
    p = {
        "trigger": {"emitter": {"pick": "a"}, "rpc": {"pick": "b"}},
        "windows": {m: {"pick": "c"} for m in r.a.SHIFTS},
    }
    assert r.choice(p)["agreement"] is None
    p["windows"]["now"]["pick"] = "b"
    assert r.choice(p)["agreement"] == "b"


def test_early_mixed():
    p = {"trigger": {"first_errors": [-30, -5, -1]}}
    assert [r.timing(p, v) for v in (0, 1, 29, 30)] == [
        "early",
        "mixed",
        "mixed",
        "after",
    ]
    assert r.timing({"trigger": {"first_errors": []}}, None) == "none"


def test_cannot_claim_early_correct_or_uncovered():
    truth = {
        k: {"target": "b", "delta": d}
        for k, d in zip("abcd", (0, 10, 30, None), strict=True)
    }
    dispatches = {
        k: {"case": k[0], "last": {"service": s}}
        for k, s in zip(("a", "b", "b2", "c", "d"), "aaaba", strict=True)
    }
    out = r.compare({"a": "b", "b": "b", "c": "c", "d": None}, truth, dispatches)
    assert out["early"] == ["a"] and out["hit"] == ["b"]
    assert out["gains"] == ["b", "b2"] and out["gain_cases"] == ["b"]
    assert out["losses"] == ["c"] and out["wrong"] == ["c"]


def test_rebuild_scores_from_public_counts():
    saved = r.verified()
    score = saved["score"]
    assert score["alerts"] == {"mixed": 3, "after": 27}
    assert [len(score["all"][k]["hit"]) for k in r.METHODS] == [0, 30, 17, 1, 27, 17]
    for g in score["common"].values():
        assert len(g["rpc"]["hit"]) == g["rpc"]["total"]
    assert score["all"]["now"]["gain_cases"] == ["u023", "u026", "u028"]


def test_snapshot():
    assert r.a.DOC.with_suffix(".html").read_text(encoding="utf8") == r.render()
