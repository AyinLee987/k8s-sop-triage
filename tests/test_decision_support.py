from scripts import decision_support as t


def test_actual_emitter_and_literal_words_only():
    page = {
        "metrics": [["orders-db_workload", 1]],
        "trace": [
            ["api", "GET orders/2", [], [], 2],
            ["api", "POST pre-orders/s", [], [], 1],
        ],
        "services": ["api", "orders"],
    }
    v = t.observe("api", "orders", page)
    assert v["metric"] == v["trace"] == v["initial"] == []
    assert v["meta"]["metric_unmapped"] == ["orders-db"]
    assert v["mention"] == [1]
    assert v["alerts"] == [
        "missing",
        "trace_absent",
        "changed",
        "conflict",
        "change_missing",
    ]
    assert t.observe("api", "api", page)["trace"] == [1, 2]


def test_tie_does_not_dirty_conflict():
    page = {
        "metrics": [{"name": "s_t"}],
        "services": ["s", "a", "b"],
        "trace": [{"service": k, "operation": "s", "change": 3} for k in ("a", "b")],
    }
    v = t.observe("s", "s", page)
    assert v["metric"] == v["initial"] == [1]
    assert v["meta"]["top"] is None and v["meta"]["tie_names"] == 2
    assert v["alerts"] == ["trace_absent"]


def test_wrong_alternative_still_identifies_two_wrong_choices():
    row = {
        "a": "a",
        "b": "b",
        "truth": "c",
        "error": "both",
        "send": True,
        "meta": {"top": "d"},
    }
    got = t.baseline({"x": row}, "trace")
    assert got["earliest"] == got["exact"] == got["exact_wrong_service"] == 1
    assert got["correct"] == got["rescued_send"] == 0
    assert t.opportunities({"x": row})["union"] == ["x"]
    assert not t.opportunities({"x": row})["advance"]


def test_frozen_batches():
    d = t.verified()
    assert not d["gate"]["advance"]
    assert d["gate"]["wrong_send"] == d["gate"]["overlap"] == ["q049"]
    assert d["gate"]["hard"] == ["q027", "q036", "q049", "t090"]
    for g, total, missing in zip(t.GROUPS, (90, 70, 12), (0, 11, 1), strict=True):
        group = d["groups"][g]
        summary = group["summary"]
        assert summary["totals"]["budget"] == total
        assert summary["alerts"]["missing"]["observed"]["budget"] == missing
        for v in group["rows"].values():
            assert ("missing" in v["alerts"]) == ("database" in v["alerts"])
            assert v["initial"] and not v["truth"].endswith("-mongo")
    summary = d["groups"]["R405"]["summary"]
    assert summary["alerts"]["missing"]["random"]["second_wrong"] == [11 * 12, 70]
    assert summary["rules"]["trace"]["lost_send"] == 8
    assert summary["rules"]["trace"]["exact_wrong_service"] == 1
