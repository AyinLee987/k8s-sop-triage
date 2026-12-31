import pytest

from scripts import rank_windows as w


def sample(vals, start=0):
    pd = pytest.importorskip("pandas")
    return pd.DataFrame({"time": range(start, start + len(vals)), "a_cpu": vals})


def test_windows_fail_closed():
    left = sample([1, 2, 1, 2])
    right = sample([3, 4, 5, 6], 4)
    assert w.compare(left, right, 4)["metric"] == "a_cpu"
    assert w.compare(left, right.iloc[:3], 4)["reason"] == "short"
    assert w.compare(left, left, 4)["reason"] == "order"
    assert w.compare(left, sample([None, 9, 8, 6], 4), 4)["reason"] == "missing"
    assert w.compare(left, sample([0, 1, 0, 1], 4), 4)["reason"] == "nonpositive"
    assert (
        w.compare(left.assign(b=left.a_cpu), right.assign(b=right.a_cpu), 4)["reason"]
        == "tie"
    )


def test_no_fill_across_boundary(monkeypatch):
    left = sample([1, 2, 1, 22])
    right = sample([None, 4, 5, 6], 4)

    def check(frame, cut):
        assert cut == 4 and frame.a_cpu.tolist() == [1, 2, 1, 22, 0, 4, 5, 6]
        return [], [4, 4]

    monkeypatch.setattr(w.q, "ranking", check)
    assert w.compare(left, right, 4)["reason"] == "nonpositive"


def test_inventory_and_disjoint_ranges():
    assert w.WINDOWS["control"][2] <= w.WINDOWS["short"][0]
    for rec in w.verified().values():
        assert rec.keys() == w.WINDOWS.keys()
        assert all(x["irregular"] == 0 for x in rec.values())
