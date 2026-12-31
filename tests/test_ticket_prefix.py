"""R405. No pilot reuse and no samples beyond the right edge."""

import pytest

from scripts import ticket_prefix as t


def data(n=60, cols=20):
    pd = pytest.importorskip("pandas")
    time = list(range(-602, n))
    return pd.DataFrame(
        {
            "time": time,
            **{f"ts-item-{i}_diskio": [j * 2.0 + i for j in time] for i in range(cols)},
        }
    )


def test_cutoff_includes_start_and_excludes_right():
    d = data(180)
    p = t.metric_page(d, 0)
    assert p["samples"] == [600, 60]
    assert p["eligible"] and len(p["metrics"]) == 20
    d.loc[d.time >= 60, "ts-item-1_diskio"] = 1e12
    d.loc[d.time < -600, "ts-item-0_diskio"] = 5e11
    assert t.metric_page(d, 0) == p


def test_incomplete_not_replaced():
    assert t.metric_page(data(29), 0)["reasons"] == ["samples"]
    assert t.metric_page(data(30), 0)["eligible"]
    assert t.metric_page(data(cols=19), 0)["reasons"] == ["metrics"]
    assert not t.metric_page(data(0), 0)["eligible"]


def test_order_and_schema():
    with pytest.raises(ValueError):
        t.metric_page(data().iloc[::-1], 0)
    with pytest.raises(ValueError):
        t.metric_page(data().assign(case=1), 0)


def test_verify_exclusion(monkeypatch):
    keys = [f"case{i}" for i in range(90)]
    pilot = t.tt.select(keys)
    monkeypatch.setattr(t.tt, "verified", lambda: {"order": t.h.digest(pilot)})
    a = t.order(keys)
    assert a == t.order(keys[::-1]) and len(a) == 78
    assert not set(pilot.values()) & set(a.values())
    assert set(a.values()) | set(pilot.values()) == set(keys)
    assert min(a) == "t013" and max(a) == "t090"
    with pytest.raises(ValueError):
        t.order(keys[:-1])
