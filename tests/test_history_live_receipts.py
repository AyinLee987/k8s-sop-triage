import pytest

from scripts import history_live_receipts as r


def record(d, n, op, data, **filters):
    text = data
    if filters.get("include"):
        text = "\n".join(s for s in data.splitlines() if filters["include"] in s)
    text = text or "(no rows)"
    (d / "observed").mkdir(exist_ok=True)
    r.h.put(
        d / f"{n:02d}.json",
        {
            "op": op,
            "n": n,
            "at": 2.34,
            "bytes": len(data.encode()),
            "digest": r.checksum(data),
        },
    )
    r.h.put(
        d / "observed" / f"{n:02d}.json",
        {"args": {"command": op, **filters}, "sha": r.checksum(text), "data": text},
    )


def test_filters(tmp_path):
    record(tmp_path, 1, "logs frontend", "hello\nworld")
    record(tmp_path, 2, "pods", "")
    record(tmp_path, 3, "logs frontend", "hello\nworld", include="wo")
    r.h.put(tmp_path / "04.json", {"op": "invalid", "n": 4})
    counts, seen = r.check_calls(tmp_path)
    assert counts == {
        "calls": 4,
        "failed": 1,
        "logs": 2,
        "repeat": 1,
        "filtered": 1,
        "complete": 2,
    }
    assert r.shared(seen, seen) == {"shared": 2, "identical": 2}
    record(tmp_path, 5, "logs frontend", "changed")
    _, later = r.check_calls(tmp_path)
    assert r.shared(seen, later) == {"shared": 2, "identical": 1}


@pytest.mark.parametrize("op,n", [("other", 1), ("deployments", 2)])
def test_reject(tmp_path, op, n):
    record(tmp_path, n, op, "data")
    with pytest.raises(ValueError):
        r.check_calls(tmp_path)


def test_full_delivery_not_merely_queried(tmp_path):
    record(tmp_path, 1, "logs frontend-abc", "one\ntwo", include="two")
    r.h.put(tmp_path / "02.json", {"n": 2, "op": "invalid"})
    record(tmp_path, 3, "logs frontend-abc", "one\ntwo")
    record(tmp_path, 4, "logs other", "one\ntwo")
    assert r.exact_delivery(tmp_path, "one\ntwo") == [3]
    assert r.exact_delivery(tmp_path, "two") == []


def test_reject_nondelivery(tmp_path):
    r.h.put(
        tmp_path / "01.json",
        {"op": "events", "n": 1, "at": 0, "bytes": 4, "digest": r.checksum("data")},
    )
    with pytest.raises(ValueError):
        r.check_calls(tmp_path)
    sub = tmp_path / "observed"
    sub.mkdir()
    r.h.put(
        sub / "01.json",
        {"args": {"command": "events"}, "sha": r.checksum("fake"), "data": "fake"},
    )
    with pytest.raises(ValueError):
        r.check_calls(tmp_path)
