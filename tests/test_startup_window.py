from copy import deepcopy

from scripts import startup_window as s


def test_strong_and_weak_signatures():
    assert s.kind("starting the email service in dummy mode.") == 1
    assert s.kind("Profiler enabled.") == 2
    assert s.kind("Tracing disabled.") == 2
    assert s.kind("Starting gRPC server on <port>") == 1
    assert s.kind("server started, Tracing disabled.") == 1
    assert s.kind("Starting request") == 0
    assert s.kind("notlistening on") == 0
    assert s.kind("A request to send order confirmation has been received.") == 0


def test_unique_selection_requires_coverage():
    row = [[1, 0, 0], [1, 0, 1], [4, 2, 1], [1, 0, 0]]
    v = {"a": deepcopy(row)}
    assert s.decision(v, "main") == ("a", "unique")
    assert s.decision(v, "early") == s.decision(v, "late") == (None, "none")
    v["a"][1] = [0, 0, 0]
    assert s.decision(v, "main") == (None, "no_baseline")
    assert s.decision(v, "loose") == ("a", "unique")
    v["a"][1] = [1, 1, 0]
    assert s.decision(v, "loose") == (None, "repeated")
    v["b"] = row
    assert s.decision(v, "main") == (None, "multiple")


def test_only_first_post_window_changes():
    row = {"diff": {"drain": [[1, 10], [0, 1], [1, 10], [2, 10], [4, 10], [5, 10]]}}
    original = deepcopy(row)
    a, b = (s.modify(row, v) for v in (0, 1))
    assert row == original
    assert s.shift.choose({"s": a}, "drain") is None
    assert s.shift.choose({"s": b}, "drain") == "s"
    assert a["diff"]["drain"][3:] == b["diff"]["drain"][3:]


def test_locked_projection():
    archived = s.verified()
    assert len(archived) == 120
    for k, item in archived.items():
        assert len(item["windows"]) == 16
        assert ("cross" in item) == k.startswith("u")
        if item.get("effect"):
            e = item["effect"]
            assert e["drop"]["remaining"] == e["random"]["remaining"]
            assert e["drop"]["removed"] == e["drop"]["marked"]
            assert e["drop"]["removed"] >= 1
