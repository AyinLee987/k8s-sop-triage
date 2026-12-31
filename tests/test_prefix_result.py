import pytest

from scripts import prefix_result as r


@pytest.fixture(scope="module")
def report():
    return r.verified()["analysis"]


def test_all_opportunities_conserved(report):
    assert report["n"] == 42
    for layer in ("main", "sensitivity"):
        obj = report[layer]
        n = obj["n"] * 15
        assert (
            n
            == sum(x["risk"] for x in obj["robust"].values())
            + obj["disagreement"]["early"]["objects"]
        )
        assert 6 * n == sum(x["denominator"] for x in obj["reread"].values())
        assert all(
            sum(z["denominator"] for z in pair.values()) == n
            for pair in obj["cross"].values()
        )
        for direction, x in obj["robust"].items():
            pairs = [
                set(map(tuple, cmp[direction]["items"]))
                for cmp in obj["pairs"].values()
            ]
            assert set(map(tuple, x["items"])) == set.intersection(*pairs)
            assert x["count"] <= x["denominator"] <= x["risk"]
            assert all(t > 8 for _, _, hits in x["locatable"] for _, t in hits)
    assert report["main"]["n"] <= report["sensitivity"]["n"]


def test_gate_cannot_use_empty_selections(report):
    e, late, *_ = r.decisions()
    excluded = {k for k in e if not all(e[k] + late[k])}
    assert sorted(excluded) == report["main"]["excluded"]
    assert report["advance"] == any(x["passed"] for x in report["gate"].values())
    for k in excluded:
        assert not any(
            q == k for c in report["main"]["robust"].values() for q, _ in c["items"]
        )
