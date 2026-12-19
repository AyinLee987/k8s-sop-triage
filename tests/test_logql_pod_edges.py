"""Endpoint math, supported clocks, and minimal marker responses only."""

import json
import sys

import pytest

from monitoring.logql import pod_edges as edges
from monitoring.logql import pod_edges_repro as replay
from monitoring.logql import pod_slow
from triage.log_time import timestamp_ns


def _args(phase=0, scope="cart", mode="upstream"):
    return {
        "pod": "frontend-f3n",
        "scope": scope,
        "mode": mode,
        "start": f"2026-12-31T23:59:00.{phase:03d}Z",
        "end": f"2027-01-01T00:{11 if scope == 'cart' else 1:02d}:00.{phase:03d}Z",
    }


@pytest.mark.parametrize("scope", ["cart", "alert"])
def test_every_millisecond_phase_both_clocks_over_midnight(scope, monkeypatch):
    queries = pod_slow.expressions(scope)
    monkeypatch.setattr(pod_slow, "expressions", lambda s: queries)
    for phase in range(1000):
        for mode in replay.MODES:
            args = _args(phase, scope, mode)
            plan = edges.plan(**args)
            start, end = (timestamp_ns(args[k]) for k in ("start", "end"))
            assert plan["metric_at_ns"] == str(end)
            step = 10**9 if mode == "upstream" else 10**6
            left, right = plan["probes"]
            assert left["only"] == "tool"
            assert right["only"] == ("tool" if mode != "upstream" or not phase else "metric")
            assert int(left["params"]["start"]) == start // step * step
            assert int(left["params"]["end"]) == start + 1
            assert [int(right["params"][k]) for k in ("start", "end")] == sorted(
                (end + 1, end // step * step + 10**6)
            )
            for side in (left, right):
                p = side["params"]
                assert p["limit"] == 1 and p["direction"] == "forward"
                assert p["query"].endswith('| __error__="" | keep pod | line_format "edge"')
                assert 'pod="frontend-f3n"' in p["query"].split("|")[0]
                assert "http_resp_took_ms >= 180" not in p["query"]
                assert ('http_req_method="POST"' in p["query"]) == (scope == "cart")
                assert type(p["start"]) is type(p["end"]) is str and int(p["end"]) > int(p["start"])


@pytest.mark.parametrize(
    "change",
    [
        {"pod": 'frontend-x" | foo'},
        {"pod": "cartservice-x"},
        {"pod": "frontend-"},
        {"pod": None},
        {"mode": "guess"},
        {"scope": "anything"},
        {"scope": "alert"},
        {"start": "2026-12-31T23:59:00.000001Z"},
        {"end": "2027-01-01T00:11:00.000000001Z"},
        {"start": "2026-12-31T23:59:00+00:00"},
        {"start": "2026-12-31T23:59:00-00:00"},
        {"start": "-720"},
        {"end": None},
        {"start": "2004-02-01T00:00:00Z", "end": "2004-02-01T00:12:00Z"},
        {"start": "2038-02-01T00:00:00Z", "end": "2038-02-01T00:12:00Z"},
    ],
)
def test_mismatches_and_unsupported_precision_rejected(change):
    with pytest.raises(ValueError):
        edges.plan(**{**_args(), **change})


def test_one_nanosecond_requires_exact_time_scope_and_marker():
    plan = edges.plan(**_args(1))
    p = plan["probes"][1]["params"]
    pod = plan["pod"]
    assert int(p["end"]) == int(p["start"]) + 1

    def read(result, **more):
        body = json.dumps({"status": "success", "data": {"resultType": "streams", "result": result}, **more})
        return replay._decode(200, body, pod, p)

    marker = [p["start"], "edge"]
    valid = {"stream": {"pod": pod}, "values": [marker]}
    assert read([valid]) and not read([])
    for invalid in [
        [valid, valid],
        [dict(valid, stream={"pod": "different"})],
        [dict(valid, stream={"pod": pod, "session": "x"})],
        [dict(valid, values=[marker, marker])],
        [dict(valid, values=[[p["start"], "raw"]])],
        [dict(valid, values=[marker + [{"trace": "x"}]])],
        [dict(valid, values=[[p["end"], "edge"]])],
        [dict(valid, values=[[int(p["start"]), "edge"]])],
    ]:
        with pytest.raises(ValueError):
            read(invalid)
    with pytest.raises(ValueError):
        read([], warnings=["partial"])
    with pytest.raises(ValueError):
        replay._decode(400, b"not valid", pod, p)


def test_cli_only_prints_the_plan(monkeypatch, capsys):
    args = _args(999)
    monkeypatch.setattr(
        sys, "argv", ["pod_edges"] + [item for key, v in args.items() for item in ("--" + key, v)]
    )
    edges.main()
    assert json.loads(capsys.readouterr().out) == edges.plan(**args)
