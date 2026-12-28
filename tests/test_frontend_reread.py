import json
from types import SimpleNamespace

import pytest

from scripts import frontend_reread as r


def completion(identifier, status=200, duration=5):
    return json.dumps(
        {
            "message": "request complete",
            "http.req.id": identifier,
            "http.req.path": "/",
            "http.req.method": "GET",
            "http.resp.status": status,
            "http.resp.took_ms": duration,
            "session": "visitor",
            "timestamp": "2026-01-01T00:01:05.056784123Z",
        }
    )


def test_exact_ends():
    page = {
        "one": "2025-12-31T23:59:59.999999999Z before\n2026-01-01T00:00:00Z early\n2026-01-01T00:02:45.000000000Z last\n2026-01-01T00:02:45.000000001Z after"
    }
    t = r.split("2026-01-01T00:02:45Z test")[0] // r.NS
    assert r.window(page, t) == "early\nlast"
    assert r.window(page, t + 30) == "last\nafter"


@pytest.mark.parametrize(
    "line",
    [
        "no time",
        "2026-01-01T00:00:00.0000000001Z error",
        "2026-01-01T00:00:00Z",
        "2026-01-01T00:00:00.1+08:00 x",
    ],
)
def test_need_utc_stamp(line):
    with pytest.raises(ValueError):
        r.split(line)


def test_equal_counts_can_hide_lost_and_new_requests():
    kept = completion("one", 503, 180)
    a = "\n".join(
        [kept, kept, completion("two", 404, 180), completion("three", 500, 1)]
    )
    b = "\n".join([kept, completion("four", 404, 183), completion("five", 500, 5)])
    before, report = r.original(a, 1767225765)
    assert report == {"route": True, "duplicates": 1, "reference": [3, 1, 2, 1]}
    after, dup = r.rows(b)
    assert dup == 0
    assert r.compare(before, after) == {
        "all": [1, 2, 2],
        "slow_not_5xx": [0, 1, 1],
        "errors": [1, 1, 1],
        "slow_errors": [1, 0, 0],
    }


def test_same_request_changed():
    a, _ = r.rows(completion("same", 503, 180))
    b, _ = r.rows(completion("same", 503, 179))
    with pytest.raises(ValueError, match="conflict"):
        r.compare(a, b)


def test_per_pod_limit_without_calling_kubectl():
    calls = []

    def filt(logs, params):
        calls.append((params.pod_name, params.limit))
        return logs[-params.limit :] if params.limit else logs, len(logs)

    api = SimpleNamespace(
        _parse_kubectl_logs=lambda _, text: SimpleNamespace(
            logs=[SimpleNamespace(timestamp_ms=1) for _ in text.splitlines()]
        ),
        FetchPodLogsParams=lambda **kw: SimpleNamespace(**{"limit": None, **kw}),
        filter_logs=filt,
        format_logs=lambda rows, _: "\n".join("msg" for _ in rows),
    )
    inputs = {"A": "x\n" * 131, "B": "x\n" * 2}
    assert len(r.render(api, inputs, 1767225765, 100).splitlines()) == 102
    assert len(r.render(api, inputs, 1767225765, None).splitlines()) == 133
    assert calls == [("A", 100), ("B", 100), ("A", None), ("B", None)]
