import pytest

from scripts import alert_transfer as t


def test_same_rule():
    data = t.verified()["cases"]
    assert len(data) == 90 and "q058" in data
    for item in data.values():
        group = item["trigger"]
        assert not group["first_errors"] or len(group["first_errors"]) >= 3
        assert all(m in group for m in ("rpc", "traffic", "emitter"))


def test_all_calls_and_endpoint():
    pa = pytest.importorskip("pyarrow")
    now = 1_700_000_000

    def span(tid, s, code, svc):
        return {
            "traceID": tid,
            "startTime": (now + s) * 10**6 - 100,
            "duration": 100,
            "statusCode": code,
            "serviceName": "up",
            "operationName": "/shop." + svc + "/Get",
        }

    tr = pa.Table.from_pylist(
        [
            span("x", -61, 9, "x"),
            span("a", -60, 9, "down"),
            span("a", -60, 9, "down"),
            span("b", -2, 13, "down"),
            span("c", -1, 14, "down"),
            *(span(str(i), -5, None if i % 2 else 0, "popular") for i in range(4)),
            span("late", 0, 9, "x"),
        ]
    )
    names = ["up", "down", "x", "popular"]
    end, p = t.a.trace_packet(tr, names)
    # At -2 the row from -61 is still present, so this is the first burst.
    assert end == now - 1 and p["rpc"]["votes"] == {"down": 2, "x": 1}
    assert t.traffic(tr, end, names)["votes"] == {"down": 2, "x": 1, "popular": 4}
    tr = pa.Table.from_pylist([span("x", -62, 9, "x"), *tr.slice(1).to_pylist()])
    end, p = t.a.trace_packet(tr, names)
    assert end == now and p["rpc"]["votes"] == {"down": 3}
    assert p["emitter"]["pick"] == "up"
    assert t.traffic(tr, end, names)["votes"] == {"down": 3, "popular": 4}
    assert t.traffic(tr, None, names)["pick"] is None
