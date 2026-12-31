import pytest

from scripts import relay_checkpoint as c


def test_count_only_actual_slots_and_overlaps():
    chosen = {"a": ["frontend", "cartservice"], "b": None, "c": [], "d": ["frontend"]}
    sham = {"a": ["frontend", "adservice"], "b": None, "c": [], "d": ["frontend"]}
    meta = {k: {"seen": ["frontend"]} for k in chosen}
    assert c.match(chosen, sham, meta) == {
        "filled": 2,
        "slots": 3,
        "backfill": ["a"],
        "matching": ["d"],
        "overlap": [["a", "frontend"], ["d", "frontend"]],
        "unseen": [["a", "cartservice"]],
    }


def test_guard_does_not_allow_handoffs_on_only_one_fault(monkeypatch):
    monkeypatch.setattr(c.s, "intake", lambda *x: {"f-r1": ["cartservice"]})
    monkeypatch.setattr(c.s, "assignments", lambda *x: ({}, {"f-r1": ["frontend"]}))
    monkeypatch.setattr(c, "labels", lambda *x: {"f-r1": ["frontend"]})
    with pytest.raises(ValueError):
        c.grade({}, {}, {"model": "fake"})


def test_frozen_first_read_and_second_seal():
    obj = c.verified()
    assert len(obj["initial"]) == obj["early"]["n"] == 42
    assert obj["early"]["advance"] == bool(obj["seal"])
    assert all(
        (v is None and obj["sham"][k] is None) or len(v) == len(obj["sham"][k])
        for k, v in obj["initial"].items()
    )
