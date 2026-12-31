from copy import deepcopy

import pytest

from scripts import ticket_transfer as t


def test_locked_screen():
    d = t.verified()
    assert d["ready"] and all(p["eligible"] for p in d["pages"].values())
    for p in d["pages"].values():
        assert len(p["services"]) == 69
        assert p["samples"] == [600, 600] and p["status_count"] == 0
        assert not (p["metric_tie"] or p["trace_tie"] or p["zero_first"])
        for r in p["trace"]:
            assert all(not r[w] or "errors" not in r[w] for w in ("before", "after"))
        assert "fault" not in p and "inject_time" not in p and "case" not in p


def test_masks_and_windows():
    assert (
        t.safe_name("GET /api/v1/orders/{orderId}", 7) == "GET /api/v1/orders/{orderId}"
    )
    for name in (
        "GET /api/v1/abc/123",
        "case-id",
        "inject",
        "method0000",
        "find users@domain",
    ):
        assert t.safe_name(name, 7) == "op_7"
    p = deepcopy(t.verified()["pages"]["t004"])
    p["samples"][0] = 29
    p["spans"][1] = 29
    p["trace"][0]["service"] = "other"
    for r in p["trace"]:
        r["before"] = None
    assert t.check(p) == ["metrics", "spans", "support", "unmapped"]
    assert t.METRIC.fullmatch("istio-init_mem")
    assert not t.METRIC.fullmatch("istio-init_note")


def test_blind_selection():
    examples = [str(i) for i in range(90)]
    selected = t.select(examples)
    assert len(selected) == 12 and t.select(examples[::-1]) == selected
    with pytest.raises(ValueError):
        t.select(examples[:-1])
    with pytest.raises(ValueError):
        t.inventory({"sha": t.q.REV, "siblings": []})
