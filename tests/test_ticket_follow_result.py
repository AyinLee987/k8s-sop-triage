"""R405. Export failure accounting and verify coverage before publication."""

import pytest

from scripts import ticket_follow_result as r


def fixture(monkeypatch):
    items = {f"t{i}": {"eligible": i < 7, "emitter": "b"} for i in range(8)}
    labels = {
        k: {"service": "a" if i % 2 else "b", "fault": "synthetic"}
        for i, k in enumerate(items)
    }
    old = {"service": "c", "dispatch": "hold"}
    first = dict.fromkeys(items, old)
    second = {k: dict.fromkeys("ABDM", old) for k, v in items.items() if v["eligible"]}
    second["t0"]["D"] = None
    second["t1"]["A"] = None
    second["t2"]["B"] = {"service": "b", "dispatch": "send"}
    second["t3"]["M"] = {"service": "a", "dispatch": "hold"}
    control = {"advance": True, "eligible": list(second)}
    usage = {"valid": 26}
    monkeypatch.setattr(r.traces.first, "verified", lambda: {"labels": labels})
    monkeypatch.setattr(r.traces.first.run, "verified", lambda: (first, {}))
    monkeypatch.setattr(r.t.t.prefix, "verified", lambda: {"services": list("abc")})
    monkeypatch.setattr(r.traces, "verified", lambda: items)
    monkeypatch.setattr(r.traces, "eligibility", lambda: control)
    monkeypatch.setattr(r.run, "verified", lambda: (second, usage))
    return control, usage


def test_incomplete_second_readings(monkeypatch):
    fixture(monkeypatch)
    s = r.collect()["score"]
    assert s["n"] == 8 and s["compared"] == 7 and s["stable"]["n"] == 5
    assert s["arms"]["A"]["n"] == 6 and s["arms"]["A"]["missing"] == ["t1"]
    assert s["pairs"]["AB"]["gain"] == ["t2"]
    assert s["pairs"]["MB"]["loss"] == ["t3"]
    assert not s["passed"] and s["advance"]


def test_audit_total(monkeypatch):
    _, usage = fixture(monkeypatch)
    usage["valid"] += 1
    with pytest.raises(ValueError):
        r.collect()


def test_unmatched_or_unapproved(monkeypatch):
    control, _ = fixture(monkeypatch)
    control["advance"] = False
    with pytest.raises(ValueError):
        r.collect()
    control["advance"] = True
    control["eligible"].append("t7")
    with pytest.raises(ValueError):
        r.collect()
