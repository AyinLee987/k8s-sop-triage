import pytest

from scripts import dispatch_archive as a


def fake():
    raw = {
        ("x", r): {
            "service": "x",
            "dispatch": "send",
            "evidence": "尚无明细",
            "priority": 50,
        }
        for r in a.ORIGINS
    }
    orig = {
        "x": {
            r: {"service": "x", "dispatch": "send", "sha": a.h.digest(raw["x", r])}
            for r in a.ORIGINS
        }
    }
    return orig, raw


def test_remove_routing_fields():
    records, raw = fake()
    rows, cards = a.project(records, raw)
    assert all(c == {"service": "x", "evidence": "尚无明细"} for c in cards.values())
    assert all(
        r == {"service": "x", "dispatch": "send", "word": True}
        for r in rows["x"].values()
    )


@pytest.mark.parametrize("key", ["service", "dispatch", "evidence", "priority"])
def test_bind_full_record_including_hidden_fields(key):
    records, raw = fake()
    raw["x", "first"][key] = "changed"
    with pytest.raises(ValueError):
        a.project(records, raw)


def test_require_explicit_marker():
    data, raw = fake()
    raw["x", "A1"]["evidence"] = "需要核对"
    data["x"]["A1"]["sha"] = a.h.digest(raw["x", "A1"])
    assert not a.project(data, raw)[0]["x"]["A1"]["word"]
    del raw["x", "A2"]
    with pytest.raises(ValueError):
        a.project(data, raw)
