"""Two synthetic frontend requests plus isolated RPC rows. No service process is started."""

import json
from copy import deepcopy

import pytest

from experiments.business import cart_window as window
from triage import remediate
from triage.business_probe import DEFAULT_PRODUCT

MS = 1_000_000
SESSIONS = ("b05e0031-0000-4000-8000-000000000001", "b05e0032-0000-4000-8000-000000000002")
IDS = ("synthetic-get", "synthetic-add")
STATUS = "http.resp.status"
TOOK = "http.resp.took_ms"


def stamp(ns, local=False):
    # POST starts at .500000123 UTC, so a cutoff rounded to milliseconds would be wrong.
    time, zone = ("08:00:00", "+08:00") if local else ("00:00:00", "Z")
    return f"2026-01-01T{time}.{500_000_123 + ns:09d}{zone}"


def frontend(get_end=100 * MS, post_end=180 * MS):
    def event(i, message, at, **extra):
        return at, {
            "message": message,
            "timestamp": stamp(at, local=bool(i)),
            "session": SESSIONS[i],
            "http.req.id": IDS[i],
            "http.req.method": ("GET", "POST")[i],
            "http.req.path": "/cart",
            "severity": "error" if message == "request error" else "debug",
            **extra,
        }

    events = [
        event(0, "request started", -80 * MS),
        event(0, "view user cart", -79 * MS),
        event(1, "request started", 0),
        event(1, "adding to cart", MS, product=DEFAULT_PRODUCT, quantity=2),
        event(0, "request error", get_end - MS, error="synthetic failure"),
        event(0, "request complete", get_end, **{STATUS: 500, TOOK: (get_end + 80 * MS) // MS}),
        event(1, "request complete", post_end, **{STATUS: 302, TOOK: post_end // MS}),
    ]
    return [row for _, row in sorted(events, key=lambda pair: pair[0])]


def metrics(requests, errors, slow, slow_ok, p50):
    return {
        "requests": requests,
        "http_500": errors,
        "slow_180ms": slow,
        "slow_non_error": slow_ok,
        "p50_ms": p50,
    }


@pytest.mark.parametrize(
    "get_end,post_end,inside",
    [
        (120 * MS - 1, 180 * MS, metrics(1, 0, 1, 1, 180)),
        (120 * MS, 180 * MS, metrics(2, 1, 2, 1, 200)),
        (120 * MS + 1, 180 * MS, metrics(2, 1, 2, 1, 200)),
        (100 * MS, 120 * MS - 1, metrics(0, 0, 0, 0, None)),
        (100 * MS, 120 * MS, metrics(1, 0, 0, 0, 120)),
        (100 * MS, 180 * MS - 1, metrics(1, 0, 0, 0, 179)),
        (130 * MS, 110 * MS, metrics(1, 1, 1, 0, 210)),
    ],
)
def test_window_uses_completion_at_or_after_post_start_plus_120ms(get_end, post_end, inside):
    rows = frontend(get_end, post_end)
    saved = deepcopy(rows)
    result = window._front(rows, SESSIONS)
    assert rows == saved
    assert result == {
        "get_ms": (get_end + 80 * MS) // MS,
        "post_ms": post_end // MS,
        "get_lead_ns": 80 * MS,
        "get_error_ns": get_end - MS,
        "get_end_ns": get_end,
        "post_end_ns": post_end,
        "all": metrics(
            2, 1, 1 + int(post_end >= 180 * MS), int(post_end >= 180 * MS), (get_end + 80 * MS) // MS
        ),
        "window": inside,
    }
    assert all(
        value not in json.dumps(result) for value in (*IDS, *SESSIONS, "synthetic failure", DEFAULT_PRODUCT)
    )


@pytest.mark.parametrize("index,begin", [(5, 100 * MS), (6, 180 * MS)])
@pytest.mark.parametrize("sign", [-1, 1])
def test_duration_tolerance_is_inclusive_to_the_nanosecond(index, begin, sign):
    rows = frontend()
    rows[4]["timestamp"] = stamp(90 * MS)
    boundary = begin + sign * 5 * MS
    rows[index]["timestamp"] = stamp(boundary)
    assert window._front(rows, SESSIONS)["all"] == metrics(2, 1, 2, 1, 180)
    rows[index]["timestamp"] = stamp(boundary + sign)
    with pytest.raises(ValueError):
        window._front(rows, SESSIONS)


@pytest.mark.parametrize("at", [0, 100 * MS])
def test_get_error_between_post_start_and_get_end_inclusive(at):
    rows = frontend()
    rows[4]["timestamp"] = stamp(at)
    result = window._front(rows, SESSIONS)
    assert type(result["get_error_ns"]) is int and result["get_error_ns"] == at
    rows[4]["timestamp"] = stamp(-1 if at == 0 else at + 1)
    with pytest.raises(ValueError):
        window._front(rows, SESSIONS)


def test_monitor_really_observes_each_slice_once_without_rereading(monkeypatch):
    original = remediate.observe
    samples = []

    def observe(local, since, **kwargs):
        read = local._run

        def run(*args):
            output = read(*args)
            samples.append([json.loads(line) for line in output.stdout.splitlines()])
            return output

        local._run = run
        return original(local, since, sleep=lambda _: pytest.fail("unexpected polling"), **kwargs)

    monkeypatch.setattr(remediate, "observe", observe)
    rows = frontend(get_end=99 * MS)
    result = window._front(rows, SESSIONS)
    assert samples == [rows, [rows[-1]]]
    assert result["all"] == metrics(2, 1, 1, 1, 180)
    assert result["window"] == metrics(1, 0, 1, 1, 180)


@pytest.mark.parametrize("change", [{}, {TOOK: 1}, {STATUS: 500}])
def test_monitor_refuses_duplicate_or_conflicting_completions(change):
    rows = frontend()
    with pytest.raises(ValueError):
        window._monitor([*rows, rows[-1] | change])


@pytest.mark.parametrize(
    "change", [{TOOK: -1}, {STATUS: False}, {"timestamp": "invalid"}, {"container": "sidecar"}]
)
def test_monitor_refuses_a_damaged_surviving_sample(change):
    rows = frontend()
    rows[-1].update(change)
    with pytest.raises(ValueError):
        window._monitor(rows)


@pytest.mark.parametrize(
    "index,change",
    [
        (0, {"http.req.id": ""}),
        (1, {"http.req.method": "POST"}),
        (2, {"session": SESSIONS[0]}),
        (3, {"product": "OTHER"}),
        (3, {"quantity": 1}),
        (3, {"quantity": 2.0}),
        (3, {"quantity": True}),
        (3, {"timestamp": stamp(-MS)}),
        (4, {"http.req.id": IDS[1]}),
        (4, {"http.req.path": "/cart/checkout"}),
        (4, {STATUS: 503}),
        (5, {"timestamp": "2026-01-01T00:00:00.600000123"}),
        (5, {"timestamp": "2026-01-01T00:00:00+14:30"}),
        (5, {"timestamp": None}),
        (5, {"session": "other"}),
        (5, {STATUS: 503}),
        (5, {STATUS: 500.0}),
        (5, {TOOK: "180"}),
        (6, {"http.req.id": "foreign"}),
        (6, {STATUS: 200}),
        (6, {STATUS: "302"}),
        (6, {TOOK: False}),
        (6, {TOOK: 180.0}),
        (6, {TOOK: -1}),
    ],
)
def test_route_session_request_arguments_and_completions_are_bound(index, change):
    rows = frontend()
    rows[index].update(change)
    with pytest.raises(ValueError):
        window._front(rows, SESSIONS)


def test_require_exactly_two_complete_overlapping_requests_get_first():
    rows = frontend()
    reused = [row | {"http.req.id": IDS[0]} for row in rows]
    nonoverlap = deepcopy(rows)
    nonoverlap[4]["timestamp"] = stamp(-2 * MS)
    nonoverlap[5].update({"timestamp": stamp(-MS), TOOK: 79})
    incomplete = deepcopy(rows)
    del incomplete[1]["message"]
    for bad in (
        reused,
        nonoverlap,
        incomplete,
        [None, *rows[1:]],
        rows[:4] + rows[5:],
        rows[:-1],
        rows + [rows[-1]],
        rows[2:4] + rows[:2] + rows[4:],
        [*rows[:4], rows[5], rows[4], rows[6]],
    ):
        with pytest.raises(ValueError):
            window._front(bad, SESSIONS)
    for sessions in (None, SESSIONS[:1], SESSIONS + ("other",), SESSIONS[::-1], (SESSIONS[0],) * 2):
        with pytest.raises(ValueError):
            window._front(rows, sessions)


@pytest.fixture
def rpc():
    return [
        {"session": 11, "method": "cartservice.GetCart", "lines": 0, "status": "OK"},
        {"session": 22, "method": "cartservice.GetCart", "lines": 0, "status": "OK"},
        {"session": 11, "method": "cartservice.GetCart", "lines": 0, "status": "FailedPrecondition"},
        {"session": 22, "method": "cartservice.AddItem", "status": "OK"},
        {"session": 11, "method": "cartservice.GetCart", "lines": 0, "status": "OK"},
        {"session": 22, "method": "cartservice.GetCart", "lines": 1, "status": "OK"},
    ]


def test_only_the_two_in_flight_rpcs_may_finish_in_either_order(rpc):
    assert window._rpc(rpc) == (11, 22)
    rpc[2], rpc[3] = rpc[3], rpc[2]
    saved = deepcopy(rpc)
    assert window._rpc(rpc) == (11, 22)
    assert rpc == saved
    for bad in (
        rpc[:-1],
        rpc + [rpc[-1]],
        [None, *rpc[1:]],
        [rpc[1], rpc[0], *rpc[2:]],
        [*rpc[:4], rpc[5], rpc[4]],
    ):
        with pytest.raises(ValueError):
            window._rpc(bad)


@pytest.mark.parametrize(
    "index,change",
    [
        (0, {"session": 0}),
        (0, {"session": 11.0}),
        (0, {"lines": False}),
        (1, {"session": 11}),
        (1, {"session": True}),
        (1, {"lines": 1}),
        (2, {"status": "Unavailable"}),
        (2, {"status": "OK"}),
        (2, {"session": 22}),
        (2, {"lines": 1}),
        (3, {"status": "FailedPrecondition"}),
        (3, {"method": "cartservice.GetCart"}),
        (3, {"session": 11}),
        (3, {"lines": 0}),
        (4, {"lines": 1}),
        (4, {"status": "FailedPrecondition"}),
        (5, {"session": 11}),
        (5, {"lines": 2}),
        (5, {"lines": True}),
        (5, {"lines": 1.0}),
    ],
)
def test_rpc_requires_exact_empty_prechecks_failure_success_and_readbacks(rpc, index, change):
    rpc[index].update(change)
    with pytest.raises(ValueError):
        window._rpc(rpc)
