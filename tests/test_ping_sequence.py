import pytest

from scripts import ping_sequence as r


def test_bound():
    d = r.verified()
    assert d["counts"]["C"]["ordered"] == 1
    assert d["counts"]["C"]["invalid"] == 1
    assert d["counts"]["C"]["changed_priority"] == 1
    assert d["counts"]["C"]["resolved"] == 0
    assert not d["advance"]
    rows = [
        {**s, "timing": "ordered" if s["timing"] == "invalid" else s["timing"]}
        for s in d["rows"]
    ]
    assert r.advance(rows)
    assert r.advance(rows[:-1] + [{**rows[-1], "timing": "stop"}])
    assert not r.advance(
        [{**s, "timing": "stop"} if s["job"][-1] == "C" else s for s in rows]
    )


def example(at=3, note=1):
    cfg = {"X": {"route": "test", "ms": 120}}
    text = r.t.service.reply(cfg, "X")
    rec = {
        "events": [
            ["note", note, {"matched": True}],
            ["start", 3],
            ["done", 5, "X", r.h.digest(text)],
            ["final", 6, {"ok": True}],
            ["usage", 7, [1, 1, 1]],
        ],
        "began": 0,
        "end": 8,
        "code": 0,
    }
    wire = [
        {
            "ok": True,
            "at": at,
            "ready": 4,
            "page": "X",
            "digest": r.hashlib.sha256(text.encode()).hexdigest(),
        }
    ]
    return rec, wire, cfg, "B"


@pytest.mark.parametrize(
    ("at", "note", "label"),
    [
        (2, 1, "ordered"),
        (1, 1, "unresolved"),
        (4, 3, "unresolved"),
        (1, 2, "unresolved"),
    ],
)
def test_two_clocks(at, note, label):
    assert r.audit(*example(at, note))["timing"] == label


def test_corrupt_page():
    rec, wire, cfg, arm = example()
    cfg["X"]["ms"] += 1
    with pytest.raises(ValueError):
        r.audit(rec, wire, cfg, arm)


def test_bad_and_missing():
    rec, wire, cfg, arm = example()
    assert not r.audit(rec, [], cfg, arm)["clean"]
    assert not r.audit(rec, wire + wire, cfg, arm)["clean"]
    rec["events"].pop(0)
    assert r.audit(rec, wire, cfg, arm)["timing"] == "absent"
    rec["events"] = rec["events"][2:]
    assert r.audit(rec, [], cfg, arm)["timing"] == "stop"
