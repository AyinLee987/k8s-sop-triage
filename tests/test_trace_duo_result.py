from scripts import trace_duo_result as r


def test_direction_support_is_per_row_and_window():
    rows = [
        {"source": a, "method": "M", "target": "T", "id": i}
        for i, a in enumerate(("a", "b"), 1)
    ]
    raw = {
        "groups": [[j, a, "M", 40] for j in range(2) for a in "ab"],
        "pairs": [[j, a, "T", "M", 32] for j in range(2) for a in "ab"],
    }
    assert r.support(rows, raw)["supported"]
    raw["pairs"][-1][-1] = 31
    assert not r.support(rows, raw)["supported"]
    raw["pairs"][-1] = [1, "T", "b", "M", 40]
    assert not r.support(rows, raw)["supported"]
    assert not r.support([], raw)["supported"]


def test_abstain_and_wrong_to_wrong():
    rows = {
        str(i): {"targets": {"duo": proposal}, "first": orig, "label": "A"}
        for i, (proposal, orig) in enumerate(
            [("A", "B"), ("C", "A"), ("C", "B"), (None, "A")]
        )
    }
    out = r.score(rows, "duo")
    assert (out["before"], out["after"]) == (2, 2)
    assert out["gain"] == ["0"] and out["loss"] == ["1"] and out["still_wrong"] == ["2"]


def test_replay():
    obj = r.verified()
    for group in obj["stats"].values():
        for block in group.values():
            assert len(block["conflict"]) == sum(
                len(block[k]) for k in ("gain", "loss", "still_wrong")
            )
            assert block["after"] == block["before"] + len(block["gain"]) - len(
                block["loss"]
            )
