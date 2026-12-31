from scripts import trace_duo as d


def point(s, change, method="svc.A/X", count=30):
    return {
        "service": s,
        "operation": method,
        "before": {"requests": count, "p50_ms": 2},
        "after": {"requests": 30, "p50_ms": 2 + change},
    }


def test_higher_maximum_does_not_override_weaker_partner():
    rows = [
        point("x", 100, "pkg.B/Y"),
        point("y", 1, "pkg.B/Y"),
        point("z", 5),
        point("y", 5, "/svc.A/X"),
        point("w", 5),
    ]
    pick = d.choose(rows, ["a", "b"])
    assert [r["id"] for r in pick["selected"]] == [3, 4]
    assert pick["targets"] == {
        "one": "b",
        "top": "b",
        "duo": "a",
        "matched": "b",
        "paired": "b",
    }
    assert not pick["top_two"]


def test_drop_normalized_duplicate_sparse_service_and_no_increase():
    rows = [
        point("x", 1),
        point("x", 2, "/svc.A/X"),
        point("y", 1),
        point("a", 2),
        point("w", 2, count=29),
        point("z", 0),
    ]
    pick = d.choose(rows, ["a"])
    assert pick["one_id"] == 3
    assert not pick["selected"] and pick["targets"]["matched"] is None
    rows[0]["after"] = None
    assert not d.choose(rows, ["a"])["selected"]


def test_prioritize_larger_peak_then_earlier_positions():
    rows = [
        point("x", 2),
        point("y", 2),
        point("x", 2, "z.B/Y"),
        point("y", 3, "z.B/Y"),
    ]
    assert d.choose(rows, ["a", "b"])["targets"]["duo"] == "b"
    assert d.choose(rows[:2], ["a", "b"])["top_two"]


def test_same_coverage():
    for obj in d.verified().values():
        assert set(obj["targets"]) == set(d.METHODS)
        assert all(
            bool(obj["targets"][k]) == bool(obj["selected"])
            for k in ("duo", "paired", "matched")
        )
