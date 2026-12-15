"""Hold the short prompt and private crossover matrix fixed while facts change."""

import json

import pytest

from experiments.log_sample import route_limits as limits
from experiments.log_sample import route_trial


def test_replay_is_stable_and_exports_only_synthetic_counts_and_routes():
    result = limits.reproduce()
    data = json.dumps(result, allow_nan=False)
    assert result["synthetic"] is True
    assert result == json.loads(data) == limits.reproduce()
    assert "synthetic-request-" not in data and "synthetic-visitor-" not in data
    assert "0PUK6V6EV0" not in data
    assert result["summary"] == {
        "pairs": 5,
        "summary_equal": 5,
        "compact_equal": 5,
        "matrix_equal": 5,
        "full_different": 3,
    }
    for case in result["cases"].values():
        assert case["summary_equal"] and case["compact_equal"] and case["matrix_equal"]
        assert "≥180 毫秒的共 2 笔" in case["compact"]
        for events in case["samples"]:
            assert f"共 {len(events)} 个" in case["summary"]
            for group in ("checkout", "other"):
                times = [
                    e["ms"] for e in events if (e["route"] == "POST /cart/checkout") == (group == "checkout")
                ]
                assert case["matrix"][group] == [
                    sum(t < 180 for t in times),
                    times.count(180),
                    sum(t > 180 for t in times),
                ]


def _column(table, route, name):
    header = next(line for line in table.splitlines() if line.startswith("方法与路径 | "))
    row = next(line for line in table.splitlines() if line.startswith(route + " | "))
    index = header.split(" | ")[1].split().index(name)
    return int(row.split(" | ")[1].split()[index])


@pytest.mark.parametrize(
    "name,route,column",
    [
        ("slow_5xx", "GET /product/*", "≥180且5xx"),
        ("slow_add", "POST /cart", "≥180"),
        ("currency_5xx", "POST /setCurrency", "5xx"),
    ],
)
def test_only_full_rendering_separates_route_observations(name, route, column):
    case = limits.reproduce()["cases"][name]
    assert case["full_different"]
    assert [_column(t, route, column) for t in case["tables"]] == case["truth"] == [0, 1]
    if name == "slow_5xx":
        # Even the separate 5xx and slow counts are identical for that route.
        left, right = case["tables"]
        diffs = [(a, b) for a, b in zip(left.split(), right.split(), strict=True) if a != b]
        assert diffs == [("0", "1")]
    elif name == "slow_add":
        assert [_column(t, "GET /cart", "≥180") for t in case["tables"]] == [1, 0]
    else:
        assert [_column(t, "GET /product/*", "5xx") for t in case["tables"]] == [1, 0]


@pytest.mark.parametrize("name", ["strict_cart", "slow_cart_4xx"])
def test_private_matrix_and_full_table_still_cannot_resolve_some_cart_claims(name):
    case = limits.reproduce()["cases"][name]
    left, right = case["tables"]
    assert not case["full_different"] and left == right
    assert case["column"] is None
    carts = [[e for e in rows if e["route"] == "GET /cart"] for rows in case["samples"]]
    if name == "strict_cart":
        assert _column(left, "GET /cart", "≥180") == 2
        assert [sum(e["ms"] > 180 for e in cart) for cart in carts] == case["truth"] == [1, 2]
    else:
        assert _column(left, "GET /cart", "≥180") == _column(left, "GET /cart", "4xx") == 1
        truth = [sum(e["ms"] >= 180 and e["status"] // 100 == 4 for e in cart) for cart in carts]
        assert truth == case["truth"] == [0, 1]


def test_a_changed_compact_renderer_cannot_silently_invalidate_the_pairs(monkeypatch):
    monkeypatch.setattr(route_trial, "_short", lambda table: json.dumps(table))
    with pytest.raises(ValueError, match="identical short"):
        limits.reproduce()
