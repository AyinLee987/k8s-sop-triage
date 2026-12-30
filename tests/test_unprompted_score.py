from scripts import unprompted_score as s


def test_only_exact_service_and_overlapping_original_passage_count():
    block = [100, 200]
    item = [700, 800]

    def claim(k, where):
        return {"service": k, "location": where}

    guesses = [
        claim("frontend", [110, 128]),
        claim("emailservice", [720, 760]),
        claim("emailservice", [90, 110]),
    ]
    assert s.hits(guesses, "emailservice", block, item) == {
        "named": [2, 3],
        "located": [2, 3],
        "passage": [3],
        "item": [2],
    }
    assert not s.intersects([10, 100], block)
    assert not s.intersects("multiple", block)
    assert s.hits(None, "cartservice", block, item) is None


def test_unresolved_and_unbound_named_cases():
    got = s.hits(
        [{"service": "redis-cart", "location": "absent"}],
        "redis-cart",
        [0, 1],
        [10, 14],
    )
    assert (
        got["named"] == [1]
        and not got["located"]
        and not got["passage"]
        and not got["item"]
    )


def test_intersection_by_service_not_passage():
    key = "x"
    ref = {
        "papers": {key: {"list": {"rows": [{"C": ["emailservice", "cartservice"]}]}}}
    }
    data = {"jobs": {"1": [key, 1], "2": [key, 2]}, "rows": {}}
    for i in ("1", "2"):
        data["rows"][i] = {
            "marks": [
                {"service": "emailservice", "location": [3, 10]},
                {"service": "redis-cart", "location": [5, 10]},
                {"service": None, "location": "absent"},
            ]
        }
    result = s.workload(data, ref)
    assert result["screen"] == {"rows": 1, "services": 2, "reports": 1}
    assert result["proposed"]["spans"] == result["proposed"]["services"] == 2
    assert result["proposed"]["warnings"] == 6
    assert result["both"]["warnings"] == 2
    assert result["both"]["spans"] == result["both"]["services"] == 1


def test_mixed_service_line_is_not_the_same_target():
    from scripts import unprompted_review as audit

    data = s.check()
    result = audit.check()
    out = result["details"]
    assert result["lost"] == 10 and result["reports"] == 6
    assert (result["both_useful"], result["useful_split"]) == (8, 2)
    assert out["FL04-r3"]["1"]["full"] == [2]
    assert out["FL04-r3"]["2"]["service"] == [[1, 2, 1]]
    assert out["FL04-r3"]["2"]["passage_only"] == [2]
    assert not out["FL04-r3"]["2"]["full"]
    for r in out["FV07-r3"].values():
        assert not r["service"] and not r["full"] and r["passage_only"] == [3]
    assert data["summary"]["effort"]["proposed"]["warnings"] == 116
    assert data["summary"]["effort"]["both"]["warnings"] == 93
    assert not data["summary"]["issues"]
