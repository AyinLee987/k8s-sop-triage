"""Ensure the two feedback formats carry matching statistics without supplying the target cut."""

import pytest

from scripts import handoff_ledger_score as s

q, m = s.q, s.m


def test_ledger_prefix_and_tail():
    rows = [m.Event(i, i, i % 6, i % 3, 200, i % 2 == 0, False, i) for i in range(104)]
    raw = q.ledger(rows, 0, "rows").splitlines()
    compact = q.ledger(rows, 0, "prefix").splitlines()
    assert len(raw) == 105 and len(compact) == 8
    assert raw[-4:] == compact[-4:]
    assert str(m.histogram(rows[:100])) in compact[1]
    assert "50 笔" in compact[1]
    assert "[[0,34],[1,33],[2,33]]" in compact[2]
    assert q.ledger(rows, 0, "ask") == q.ledger(rows, 0, "read") == ""


def test_design_balance():
    jobs = q.design()
    assert len(jobs) == 24
    assert {tuple(v) for v in jobs.values()} == {
        (a, b, r) for a in "ABC" for b in q.ARMS for r in (1, 2)
    }
    assert q.clock((24 * 3600 + 4) * m.SEC + 5) == "00:00:04.000000005"


def answer():
    return {
        "action": "change",
        "line": 3,
        "quote": "末条为 20:04:45.226",
        "rank": 506,
        "n": 511,
        "last": "20:04:46.648",
        "routes": [48, 220, 126, 61, 22, 34],
        "p": [7, 63, 126],
        "ads": 268,
        "alternate": 515,
    }


def test_all_fields_required():
    r = answer()
    v = q.parse({3: r["quote"]}, r)
    assert "repaired" in s.outcomes("B", v)
    for k in (
        "rank",
        "n",
        "line",
        "alternate",
        "last_ms",
        "ads",
        "p",
        "routes",
        "cites_endpoint",
    ):
        assert "repaired" not in s.outcomes("B", v | {k: 0})
    assert "damaged" in s.outcomes("A", v)
    assert "repaired" not in s.outcomes("B", q.parse({3: "other"}, r))
    with pytest.raises(ValueError):
        q.parse({3: r["quote"]}, r | {"routes": [511]})


def test_stated_interval_without_claimed_last():
    r = answer() | {
        "action": "hold",
        "line": 0,
        "quote": "",
        "last": "",
        "rank": -1,
        "alternate": -1,
    }
    v = q.parse({}, r)
    assert "preserved" in s.outcomes("C", v)
    assert "retained" not in s.outcomes("C", v)
    assert "damaged" in s.outcomes("C", v | {"last_ms": 4})
    assert s.outcomes("B", None) == ["invalid"]
