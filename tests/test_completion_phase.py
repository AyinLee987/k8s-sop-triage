"""Verify phase invariance and resist burst, periodic input and undersampling."""

import pytest

from scripts import completion_phase as c

MS = c.m.MS


def samples():
    return [c.Row(500 * i * MS, 100 + i % 10 * 10, None) for i in range(60)]


def test_constant_phase_spread_arrival_and_offset_invariance():
    rows = samples()
    ref = c.phase(rows)
    assert ref["test"] and ref["end"][1] == 1
    for offset in (1690901234500000000, -15709381391):
        assert c.phase([r._replace(end=r.end + offset) for r in rows]) == ref
    assert abs(c.vector([0, 50 * MS], 100)) == pytest.approx(0, abs=1e-8)


def test_periodic_inputs_and_no_phase_holdout():
    rows = samples()
    locked = [r._replace(ms=100) for r in rows]
    assert not c.phase(locked)["test"]
    rephased = [r._replace(end=r.end + (i >= 30) * 30 * MS) for i, r in enumerate(rows)]
    test = c.phase(rephased)
    assert test["projection"] < 0 and not test["test"]


def test_ineligible_is_not_a_negative():
    assert c.phase([])["test"] is None
    assert c.phase(samples()[:29])["test"] is None
    assert c.phase([c.Row(i * MS, 190, None) for i in range(40)])["test"] is None
    assert c.phase(samples()[:30])["test"]


def test_signed_controls():
    data = c.check()
    assert len(data) == 12
    assert {k for k, d in data.items() if d["cuts"]["50"]["test"]} == {"250FV08"}
    assert data["FL04-r2"]["cuts"]["50"]["direct"] == 0
    assert all(
        data[key]["cuts"]["50"]["test"] is False for key in ("201FV01", "250FV01")
    )
    assert data["233FL06"]["cuts"]["50"]["test"] is None
