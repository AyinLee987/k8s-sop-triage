from statistics import median

import pytest

from scripts import cart_switch_bounds as b

T = 25_000_000


@pytest.mark.parametrize("missing", [0, 1, 2, 3, 11, 12, 13, 23, 24])
def test_missing_mass_cannot_narrow_complete_range(missing):
    observed = list(range(10, 10 + 24 - missing))
    res = b.limits(observed)
    assert (res["p95"][1] is None) == (missing >= 2)
    assert (res["median"][1] is None) == (missing >= 12)
    for x in (0, 15, 10**9):
        full = sorted(observed + [x] * missing)
        for metric, actual in (("median", median(full)), ("p95", full[22])):
            lo, hi = res[metric]
            assert lo <= actual and (hi is None or actual <= hi)


def test_unbounded_subtraction_and_exact_threshold():
    assert b.delta([1, None], [10, None]) == [None, None]
    assert b.delta([1, None], [10, 33]) == [-32, None]
    assert b.delta([1, 7], [10, None]) == [None, -3]
    assert b.state([T, None]) == "yes"
    assert b.state([None, T]) == "unknown"
    assert b.state([None, T - 1]) == "no"


def test_same_pair_and_exact_reverse():
    def win(arm, cart, post):
        return {
            "arm": arm,
            "stage": 1 if arm == "B" else 2,
            "cart": dict.fromkeys(("median", "p95"), cart),
            "http": {
                k: dict.fromkeys(("median", "p95"), post if k != "get" else 1)
                for k in b.grade.OUTER
            },
        }

    high = win("B", [T, T], T)
    assert b.pair(high, win("A", [0, 0], T))["reverse"] == "yes"
    assert b.pair(high, win("A", [0, 1], T))["reverse"] == "unknown"
    assert b.pair(high, win("A", [1, 1], T))["reverse"] == "no"
    assert b.pair(high, win("A", [2 * T, 2 * T], 2 * T))["hidden"] == "no"
    assert b.pair(high, win("A", [2 * T, 2 * T], T))["hidden"] == "yes"


def test_preserve_outer_latencies_when_rpc_timing_missing():
    paths = [{"window": 1, "seq": i, "invalid": True} for i in range(1, 25)]
    data = [[1, i + 1, i + 2, []] for i in range(24)]
    w = b.window(paths, data, 1)
    assert w["cart"]["median"] == [0, None]
    assert w["http"]["get"] == {"median": 12.5, "p95": 23}
    assert w["unknown"] == {"primary_other": 24}
    with pytest.raises(ValueError):
        b.window(paths, data[:-1], 1)


def test_client_requires_both_successful_same_session_operations():
    row = {
        "post": 302,
        "get": 200,
        "post_ns": 18,
        "get_ns": 20,
        "elapsed_ns": 38,
        "item": True,
        "recommendations": True,
        "error": None,
    }
    assert b.client(row) == [18, 20, 38]
    for key, v in [
        ("post", 200),
        ("get", 500),
        ("item", False),
        ("recommendations", False),
        ("elapsed_ns", 35),
    ]:
        with pytest.raises(ValueError):
            b.client({**row, key: v})
