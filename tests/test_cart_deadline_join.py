import json

import pytest

from scripts import cart_deadline_join as c


def fake():
    trace = "a" * 32
    key = "d" + trace
    sample = {
        "row": {"clean": True},
        "trace": trace,
        "start": c.nanos("2026-01-01T23:59:59.800000000Z"),
    }

    def event(i):
        return json.dumps(
            {
                "Category": "Microsoft.AspNetCore.Hosting.Diagnostics",
                "EventId": i,
                "Scopes": [{"TraceId": trace}, {"RequestId": "b", "ConnectionId": "c"}],
                "State": {
                    "ElapsedMilliseconds": 13.2,
                    "StatusCode": 200,
                    "Path": "/hipstershop.CartService/GetCart",
                    "Protocol": "HTTP/2",
                    "Method": "POST",
                },
            }
        )

    server = "\n".join(
        [
            "2026-01-01T23:59:59.806000000Z " + event(1),
            "2026-01-01T23:59:59.807000000Z GetCartAsync called with userId=" + key,
            "2026-01-02T00:00:00.300000001Z " + event(2),
        ]
    )
    read = ["HMGET", key, "absexp", "sldexp", "data"]
    return [sample], server, [[1, 1, 6, read], [0, 1, 0, ["ECHO", "abc"]]]


def test_public_times():
    calls, server, reads = fake()
    redis = json.dumps(reads).encode().replace(b"abc", b"\xf0\xfa")
    (row,) = c.join(calls, server, redis)
    assert row == {
        "clean": True,
        "http": 200,
        "server_ms": 13.2,
        "logged_ms": 500.000001,
        "redis_us": 6,
    }
    assert calls[0]["row"] == {"clean": True}


@pytest.mark.parametrize(
    "fault",
    ["missing", "flipped", "second_request", "no_key", "no_read", "two_reads", "time"],
)
def test_mismatch(fault):
    calls, server, reads = fake()
    first, app, last = server.splitlines()
    if fault == "missing":
        server = first + "\n" + app
    if fault == "flipped":
        server = f"{last}\n{app}\n{first}"
    if fault == "second_request":
        server = "\n".join(
            (first, app, last.replace('"RequestId": "b"', '"RequestId": "x"'))
        )
    if fault == "no_key":
        server = server.replace("userId=d", "userId=f")
    if fault == "no_read":
        reads.pop(0)
    if fault == "two_reads":
        reads[1][3] = reads[0][3]
    if fault == "time":
        calls[0]["start"] += 600_000_000
    (row,) = c.join(calls, server, json.dumps(reads).encode())
    assert not row["clean"]


def test_missing_keys():
    calls, server, reads = fake()
    with pytest.raises(ValueError, match="Redis log"):
        c.join(calls, server, json.dumps(reads[:1]).encode())
    with pytest.raises(ValueError, match="repeated"):
        c.join(calls * 2, server, json.dumps(reads).encode())
    with pytest.raises(ValueError, match="schema"):
        reads[0][3].pop()
        c.join(calls, server, json.dumps(reads).encode())
