from scripts import exclusion_names_expanded as t


def test_alias_collision_and_tokens():
    assert "a" not in t.aliases(["aservice", "a"])
    assert t.mentions("productcatalog / CART / emailservice / xcart / cart-pod", 7) == [
        ["productcatalogservice", 7, 21, False],
        ["cartservice", 24, 28, False],
        ["emailservice", 31, 43, True],
    ]


def test_long_quote_cannot_claim_another_sentence():
    row = {
        "loc": [1, 75],
        "pick": "cartservice",
        "options": {"two": ["cartservice", "emailservice"]},
        "mentions": [["emailservice", 1, 13, True]],
    }
    assert t.matches(row, "cartservice", [10, 33], "two")
    assert not t.matches(row, "emailservice", [10, 33], "two")
    assert t.matches(row, "emailservice", [1, 13], "two")
    assert not t.matches(row, "cartservice", [75, 90], "two")


def test_passage_workload():
    result = t.verified()["result"]
    assert not result["keep"]
    assert result["ceiling"] == ["004", "009", "031", "040"]
    models = result["scores"]
    assert [(models[m]["total"], models[m]["union"]["pairs"]) for m in t.METHODS] == [
        (1, 70),
        (2, 118),
        (4, 159),
        (3, 140),
        (3, 128),
        (4, 141),
    ]
    assert models["two"]["hits"] == {"004": [2], "009": [], "031": [], "040": [2]}
    assert models["list"]["hits"]["040"] == []
    assert all(
        s["union"]["spans"] == 78 and not s["union"]["removed"] for s in models.values()
    )
    assert models["two"]["other_candidates"] == {"FL04-r2": [[1, 1], [2, 1]]}
