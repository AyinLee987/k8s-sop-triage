"""One operation may contain several catalogue lookups, but never two attributed cart reads."""

from copy import deepcopy

import pytest

from scripts import cart_switch_replay as r


def make(method):
    key = ("a" * 32, "1" * 16)
    main = {
        "trace": key[0],
        "parent": key[1],
        "id": "2" * 16,
        "kind": 2,
        "name": "frontend",
        "service": "frontend",
        "lost": 0,
        "start": 100,
        "end": 12000,
        "status": 0,
        "attrs": {
            "http.method": method,
            "http.target": "/cart",
            "http.status_code": 302 if method == "POST" else 200,
        },
    }
    records = [main]
    ops = (
        ["GetProduct", "AddItem"]
        if method == "POST"
        else [
            "GetSupportedCurrencies",
            "GetCart",
            "ListRecommendations",
            "GetProduct",
            "GetProduct",
            "GetQuote",
            "Convert",
            "GetProduct",
            "Convert",
        ]
    )
    for i, op in enumerate(ops):
        service = "hipstershop." + r.RPC[op]
        records.append(
            {
                **main,
                "id": format(20 + i, "016x"),
                "parent": main["id"],
                "kind": 3,
                "name": service + "/" + op,
                "attrs": {
                    "rpc.method": op,
                    "rpc.service": service,
                    "rpc.grpc.status_code": 0,
                    "rpc.system": "grpc",
                },
                "start": 200 + i * 1000,
                "end": 201 + i * 1000 + i,
            }
        )
    return key, records


def test_direct_children_do_not_depend_on_delivery_order():
    key, records = make("GET")
    assert r.visit(key, "GET", records[::-1]) == {"read": 2, "recommend": 3}
    key, records = make("POST")
    assert r.visit(key, "POST", records[::-1]) == {"add": 2}


@pytest.mark.parametrize(
    "problem",
    [
        "unknown",
        "orphan",
        "response",
        "upstream",
        "missing",
        "extra",
        "overlap",
        "clock",
        "route",
        "partial",
        "id",
        "identity",
    ],
)
def test_fail_closed(problem):
    key, records = make("GET")
    child = records[2]
    if problem == "unknown":
        child["trace"] = "0" * 32
    elif problem == "orphan":
        child["parent"] = records[1]["id"]
    elif problem == "response":
        child["attrs"]["rpc.grpc.status_code"] = 4
    elif problem == "upstream":
        records[0]["parent"] = "3" * 16
    elif problem == "missing":
        records.remove(child)
    elif problem == "extra":
        records.append({**child, "id": "b" * 16, "start": 11800, "end": 11900})
    elif problem == "overlap":
        child["start"] = records[1]["end"] - 1
    elif problem == "clock":
        records[0]["end"] = child["end"] - 1
    elif problem == "route":
        records[0]["attrs"]["http.target"] = "/product"
    elif problem == "partial":
        child["lost"] = 1
    elif problem == "id":
        child["id"] = records[1]["id"]
    elif problem == "identity":
        child["attrs"]["rpc.service"] = "hipstershop.UnknownService"
    with pytest.raises(ValueError):
        r.visit(key, "GET", records)


def readings():
    def point(t):
        values = [3000, 100000, t, t + 1, 100 * t, 10 * t]
        return {
            "start": t * 10**9,
            "stop": t * 10**9 + 1,
            "queue": {"packets": t, "drops": 0},
            "leaf": values[:],
            "parent": values[:],
            "health": {"epoch": 112, "Readiness": [t, 0, 0], "Liveness": [t, 0, 0]},
        }

    return [point(v) for v in (1, 12, 57)]


def test_guard_both_quota_levels_and_settling_time():
    series = readings()
    assert r.counters(series, "A")["load"]["leaf"][0] == 45
    with pytest.raises(ValueError):
        r.counters(series, "B")
    for part in ("leaf", "parent"):
        bad = deepcopy(series)
        bad[1][part][0] = 30000
        with pytest.raises(ValueError):
            r.counters(bad, "A")
    series[1]["start"] = 11 * 10**9
    with pytest.raises(ValueError):
        r.counters(series, "A")


def test_export_keeps_actual_parent_edge_not_delivery_order():
    from scripts import cart_switch_edges as e

    key, records = make("GET")
    rows = e.trace(key, "GET", records[::-1])
    assert rows[-1][:2] == [0, "GET"]
    assert rows[0][0] == len(rows)
    assert all(x not in str(rows) for x in key)
    assert e.inspect(rows, "GET") == {"read": 2, "recommend": 3}
    rows[0][0] = 2
    with pytest.raises(ValueError):
        e.inspect(rows, "GET")


def test_projection_does_not_fix_out_of_order_clocks():
    from scripts import cart_switch_edges as e

    key, records = make("POST")
    rows = e.trace(key, "POST", records)
    rows[-1][2] -= 2000
    with pytest.raises(ValueError):
        e.inspect(rows, "POST")
