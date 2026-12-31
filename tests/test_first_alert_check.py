from itertools import product

import pytest

from scripts import first_alert_check as c

BASE = 1_700_000_000
NAMES = ["frontend", "adservice", "cartservice"]


def span(sec, trace, status=500, emitter="frontend", method="AdService/Get", us=0):
    return status, trace, (BASE + sec) * 1_000_000, us, emitter, method


def test_elapsed_microseconds_whole_second_batch_and_per_service_votes():
    rows = [
        span(0, "expired"),
        span(1, "a", 199, method="/hipstershop.AdService/Get"),
        span(2, "a", 400, method="grpc.hipstershop.AdService/Get"),
        span(60, "b", 1, method="AdService/Get"),
        span(59, "c", emitter="cartservice", method="CartService/Post", us=1_000_000),
        span(60, "a", emitter="cartservice", method="bad/path/name"),
        span(60, "d", emitter="other", method="unlisted/Get"),
        span(60, "d", emitter="other", method=None),
        span(61, "future"),
        span(0, None),
        span(0, " "),
        *(span(0, "ok", status) for status in (0, 200, 399, None, float("nan"))),
    ]
    cut, packet = c.inspect_traces(reversed(rows), NAMES)
    assert cut == BASE + 61
    assert packet == {
        "n": 16,
        "missing": 1,
        "no_id": 2,
        "errors": 11,
        "spans": 7,
        "first_errors": [-60, -1, -1, -1],
        "emitter": {
            "votes": {"frontend": 2, "cartservice": 2},
            "unknown": 1,
            "tie": True,
            "pick": None,
        },
        "rpc": {
            "votes": {"adservice": 2, "cartservice": 1},
            "unknown": 2,
            "tie": False,
            "pick": "adservice",
        },
    }


def test_interval_sweep_matches_distinct_ids_at_every_possible_cut():
    for seconds in product((1, 2, 60, 61, 120), repeat=4):
        data = list(zip(seconds, "aabc", strict=True))
        expected = next(
            (
                t + 1
                for t in sorted(seconds)
                if len({name for s, name in data if t - 60 < s <= t}) >= 3
            ),
            None,
        )
        assert c._trigger(data) == expected


def test_log_windows_and_boundaries():
    rows = [
        (BASE - 330, "other", ""),
        (BASE - 300, "ADService", "profiler enabled"),
        (BASE - 180, "cartservice", "starting to listen"),
        (BASE - 150, "AdService", '{"msg":"server started"}'),
        (BASE - 1, "adservice", "   "),
        (BASE, "cartservice", "server started"),
        (BASE + 29, None, None),
    ]
    n, windows = c.inspect_logs(reversed(rows), NAMES, BASE)
    assert n == len(rows)
    assert windows["now"] == {
        "reason": "unique",
        "pick": "adservice",
        "cells": {
            "adservice": [[1, 0, 1], [1, 1, 0]],
            "cartservice": [[1, 1, 0], [0, 0, 0]],
        },
    }
    assert windows["lag"]["reason"] == "multiple"
    assert windows["wait"]["reason"] == "repeated"
    assert c.inspect_logs(rows[1:-1], NAMES, BASE)[1]["lag"]["reason"] == "short"
    assert c.inspect_logs(rows[:-1], NAMES, BASE)[1]["wait"]["reason"] == "short"
    assert c.inspect_logs(rows, NAMES, None)[1]["now"] == {
        "reason": "no_alert",
        "pick": None,
    }


def test_no_alert_and_no_usable_baseline():
    cut, packet = c.inspect_traces([span(0, "a"), span(10, "a")], NAMES)
    assert cut is None and packet["spans"] == 0
    assert packet["rpc"] == {"votes": {}, "tie": False, "pick": None, "unknown": 0}
    assert c._choice({}) == ("none", None)
    assert c._choice({"svc": [[0, 0, 0], [1, 1, 0]]}) == ("no_baseline", None)


def test_seal_and_case_comparison_with_synthetic_readers(monkeypatch):
    monkeypatch.setattr(c.t, "Reader", object)
    monkeypatch.setattr(c.logs, "Reader", object)
    monkeypatch.setattr(c.logs, "candidates", lambda: NAMES)
    monkeypatch.setattr(c.t, "N", 1)
    traces = [span(0, key) for key in "abc"]
    logs = [(BASE, "frontend", "server started")]
    files = {
        "cases.parquet": [("demo", "RE3-OB", 3, 1)],
        "demo/traces.parquet": traces,
        "demo/logs.parquet": logs,
    }

    def fake_rows(reader, name, fields):
        assert not {"inject_time", "root_cause_service", "fault"}.intersection(fields)
        return iter(files[name])

    monkeypatch.setattr(c, "_rows", fake_rows)
    doc = {
        "source": [c.t.MANIFEST, c.logs.MANIFEST, c.STARTUP],
        "clock": c.h.digest({"u001": BASE + 1}),
        "cases": {
            "u001": {
                "trigger": c.inspect_traces(traces, NAMES)[1],
                "windows": c.inspect_logs(logs, NAMES, BASE + 1)[1],
                "n_logs": 1,
            }
        },
    }
    monkeypatch.setattr(c.h, "get", lambda _: doc)
    monkeypatch.setattr(c, "DIGEST", c.h.digest(doc))
    assert c.check()["alerts"] == 1
    traces[-1] = span(0, "a")
    with pytest.raises(ValueError, match="u001"):
        c.check()
