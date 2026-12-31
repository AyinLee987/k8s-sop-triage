import pytest

from scripts import path_evidence as e


def source(n=30, total=30, after=51000, gap=50020, child=15):
    return {
        "groups": [[w, s, "test", total] for w in [0, 1] for s in "ab"],
        "pairs": [
            [0, "a", "b", "test", n, 1000, 990, 20, 0],
            [1, "a", "b", "test", n, after, child, gap, 0],
        ],
    }


@pytest.mark.parametrize(
    "raw,state",
    [
        (source(), "gap"),
        (source(n=29), "sparse"),
        (source(n=32, total=40), "gap"),
        (source(n=31, total=39), "coverage"),
        (source(gap=50019), "sides"),
        (source(after=50999), "other"),
        (source(child=10991), "other"),
        (source(after=3100, child=500, gap=2600), "stable"),
    ],
)
def test_no_implicit_coverage_or_latency_rounding(raw, state):
    assert e.panel(raw)["edges"] == [["a", "b", "test", state]]


def test_aggregate_only_screen_isolates_added_value_of_paired_residual():
    r = e.evidence({"slow": [["x", "y", "test"]]}, source(gap=49999))
    assert e.endpoints(r) == {"B": {"x", "y"}, "P": {"a", "b"}, "C": set()}
    assert r["suggestion"]["service"] is None


def test_missing_post_window_cannot_substitute_stability():
    x = source()
    x["pairs"].pop()
    assert e.panel(x)["edges"][0][3] == "unpaired"
    assert e.evidence({"slow": []}, x)["stable"] == []


def test_shared_server_can_have_several_parents_and_only_one_receiving_role():
    x = source()
    for r in x["groups"]:
        if r[1] == "b":
            r[3] = 60
    for w in (0, 1):
        x["groups"].append([w, "c", "test", 30])
        x["pairs"].append([w, "c", "b", "test", *x["pairs"][w][4:]])
    assert e.evidence({"slow": []}, x)["suggestion"] == {
        "service": "b",
        "basis": "shared",
    }
    x["pairs"][-1][1:3] = ["b", "c"]
    with pytest.raises(ValueError):
        e.panel(x)


def test_total_participation_never_above_one():
    with pytest.raises(ValueError):
        e.panel(source(n=31, total=30))


def test_published_frozen_pages_rebuild():
    evidence = e.build()
    assert all(len(conditions) == 90 for conditions in evidence.values())
    for page in evidence.values():
        assert all(
            set(map(tuple, x["C"])) <= set(map(tuple, x["P"])) for x in page.values()
        )
