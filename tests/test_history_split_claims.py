import pytest

from scripts import history_split_score as sc


def test_schedule():
    jobs = sc.t.plan()
    assert len(jobs) == 36
    assert {(s, a, i, r) for s, (a, i), r in jobs.values()} == {
        (s, a, i, r)
        for s in sc.t.SLOTS
        for a in "MV"
        for i in (0, 2, 3)
        for r in (1, 2)
    }


def test_index_in_citation():
    body = ["body", 0, [0, 23]]
    a = ["list", 2, [1, 0, 20]]
    b = ["list", 3, [4, 0, 20]]
    assert sc.positions([body, a, a, b], 0) == ([2, 3], "")
    assert sc.positions([body, a], 2) == ([], "other")
    assert sc.positions([b, a], 3) == ([], "other")
    assert sc.positions([a], 2) == ([2], "")
    assert sc.positions([["list", 3, None]], 3) == ([], "uncited")
    assert sc.positions([], 3) == ([], "")
    assert sc.positions(None, 3) == ([], "missing")
    with pytest.raises(ValueError):
        sc.positions([["list", 3, [1, 0, 4]]], 3)


def simulated():
    jobs = sc.t.plan()
    true = sc.t.prior.groups()[1]
    data = {}
    for k, (s, (_, i), _) in jobs.items():
        items = [
            ["list", j, [2, 0, 8]] for j in (2, 3) if (s, j) not in true and i in (0, j)
        ]
        data[k] = {"issue": "", "marks": items, "usage": [123, 12, 3]}
    return data


def test_archived_positions_and_cost():
    result = sc.summarize(sc.h.get(sc.ROOT / "HOLMES_SPLIT_REVIEW.json"))
    assert result["cost"]["J"]["valid"] == 12
    assert result["cost"]["S"]["valid"] == 24
    for group in ("JM", "JV", "SM", "SV"):
        for i, row in enumerate(result[group]):
            assert row["selected"]["FV02-r3"] == []
            assert row["selected"]["FL04-r2"] == [2]
            assert row["selected"]["FV08-r2"] == (
                [2] if group == "JV" and i == 1 else [2, 3]
            )
            assert not (row["wrong"] or row["issues"])


def test_all_six_items():
    result = sc.summarize(simulated())
    for group in ("JM", "JV", "SM", "SV"):
        for sample in result[group]:
            assert len(sample["exact"]) == 3
            assert sample["selected"]["FV08-r2"] == [2, 3]
            assert sample["wrong"] == sample["miss"] == sample["issues"] == []
    assert result["cost"]["S"]["input"] == 2 * result["cost"]["J"]["input"]


def test_within_report_damage_and_missing_read():
    data = simulated()
    for k, (s, (a, i), r) in sc.t.plan().items():
        if s == "FL04-r2" and i == 3:
            data[k]["marks"] = [["list", 3, [3, 0, 10]]]
        if s == "FV08-r2" and i == 2:
            data[k] = {"issue": "exit", "marks": None, "usage": None}
    result = sc.summarize(data)
    row = result["SV"][0]
    assert row["wrong"] == [["FL04-r2", 3]]
    assert row["issues"] == [["FV08-r2", 2, "missing"]]
    assert row["exact"] == ["FV02-r3"]
    assert not row["miss"]
    assert len(result["JV"][0]["exact"]) == 3
    del data["001"]
    with pytest.raises(ValueError):
        sc.summarize(data)
