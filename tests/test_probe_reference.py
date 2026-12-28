"""Synthetic checks for identifying fixed-session external health requests."""

import json

import pytest

from scripts import probe_reference as probe

MS = 1_000_000
BASE = "2020-01-01T00:00:00"
T = probe.timestamp_ns(BASE + "Z")
HOME = "/"
HEALTH = "/_healthz"


def event(ns, body):
    return f"{BASE}.{ns:09d}Z " + json.dumps(
        {"timestamp": "2017-01-01T00:00:00Z", **body}
    )


def visit(
    start,
    session="steady",
    path=HEALTH,
    duration=1000,
    key=None,
    method="GET",
    status=200,
):
    common = {
        "http.req.method": method,
        "session": session,
        "http.req.id": key or f"req-{start}-{session}",
        "http.req.path": path,
    }
    return [
        event(start, {**common, "message": "request started"}),
        event(
            start + duration,
            {**common, "message": "request complete", "http.resp.status": status},
        ),
    ]


def poll(t, path=HEALTH, status=200, ms=1):
    return event(
        t,
        {
            "logger": "uptime-checker",
            "target": "frontend",
            "message": "synthetic check",
            "path": path,
            "status": status,
            "took_ms": ms,
        },
    )


def run(front, checker, tolerance=10, *, calibrate=True):
    if calibrate:
        front = [*visit(30 * MS, path=HOME), *visit(900 * MS, path=HOME), *front]
        checker = [
            poll(10 * MS, path=HOME, status="ConnectionError"),
            poll(32 * MS, path=HOME),
            poll(902 * MS, path=HOME),
            *checker,
        ]
    return probe.identify("\n".join(front), "\n".join(checker), tolerance)


@pytest.mark.parametrize("tol", [10, 50, 100])
def test_home_calibration_not_silently_replaced_with_nearest_visit(tol):
    front = [
        *visit(29 * MS, path=HOME, session="other"),
        *visit(300 * MS, session="other"),
        *visit(302 * MS),
        *visit(650 * MS),
    ]
    result = run(front, [poll(651 * MS), poll(301 * MS)], tol)
    assert (
        result["home_polls"] == 2
        and result["health_polls"] == 2
        and result["calibrated"]
    )
    assert result["all"] == [T + t * MS for t in (300, 302, 650)]
    assert result["only_time"] == [T + 650 * MS]
    assert result["external"] == [T + 302 * MS, T + 650 * MS]
    assert result["unresolved"] == []
    assert "steady" not in str(result) and "other" not in str(result)


@pytest.mark.parametrize("tol", [10, 50, 100])
@pytest.mark.parametrize("boundary", ["begin", "end"])
@pytest.mark.parametrize("outside", [False, True])
def test_both_endpoints_inside_closed_interval(tol, boundary, outside):
    stop = 450 * MS
    lo = stop - (tol + 17 + 1) * MS
    hi = stop + tol * MS
    start = lo - int(outside) if boundary == "begin" else lo
    end = hi + int(outside) if boundary == "end" else hi
    result = run(visit(start, duration=end - start), [poll(stop, ms=17)], tol)
    assert result["all"] == [T + start]
    assert result["external"] == result["only_time"] == ([] if outside else [T + start])
    assert result["unresolved"] == ([T + stop] if outside else [])


@pytest.mark.parametrize(
    "condition", ["missing", "single", "ambiguous", "inconsistent", "duplicate"]
)
def test_no_stable_home_session_means_no_fixed_attribution(condition):
    f = visit(500 * MS)
    u = [poll(501 * MS)]
    if condition != "missing":
        f += visit(25 * MS, path=HOME)
        u.append(poll(26 * MS, path=HOME))
    if condition not in ("missing", "single"):
        f += visit(
            900 * MS,
            path=HOME,
            session="other" if condition == "inconsistent" else "steady",
        )
        u.append(poll(901 * MS, path=HOME))
    if condition == "ambiguous":
        f += visit(27 * MS, path=HOME, session="second")
        f += visit(902 * MS, path=HOME, session="second")
    if condition == "duplicate":
        f += visit(26 * MS, path=HOME)
    result = run(f, u, calibrate=False)
    assert not result["calibrated"]
    assert result["only_time"] == [T + 500 * MS]
    assert result["external"] == []
    assert result["unresolved"] == [T + 501 * MS]


def test_duplicate_poll_cannot_claim_same_visit():
    result = run(visit(500 * MS), [poll(502 * MS), poll(501 * MS)])
    assert result["external"] == result["only_time"] == []
    assert result["unresolved"] == [T + 501 * MS, T + 502 * MS]


def test_failed_poll_and_home_are_not_health_visits():
    result = run(
        visit(500 * MS), [poll(501 * MS, status=500), poll(302 * MS, status="Timeout")]
    )
    assert result["external"] == result["only_time"] == result["unresolved"] == []
    assert result["all"] == [T + 500 * MS]


@pytest.mark.parametrize(
    "kwargs", [{"status": 503}, {"path": HOME}, {"method": "POST"}]
)
def test_successful_matching_get_required(kwargs):
    result = run(visit(500 * MS, **kwargs), [poll(501 * MS)])
    assert result["external"] == result["only_time"] == []
    assert result["unresolved"] == [T + 501 * MS]


@pytest.mark.parametrize(
    "change", ["missing", "wrong_id", "duplicate", "reversed", "other_path"]
)
def test_ambiguous_incomplete_or_reversed_pairs(change):
    a, b = visit(500 * MS)
    if change == "wrong_id":
        b = visit(500 * MS, key="different")[1]
    if change == "other_path":
        b = visit(500 * MS, path=HOME)[1]
    if change == "reversed":
        b = visit(500 * MS, duration=-1)[1]
    logs = [a] if change == "missing" else [a, b]
    if change == "duplicate":
        logs.append(b)
    result = run(logs, [poll(501 * MS)])
    assert result["external"] == result["only_time"] == []
    assert result["unresolved"] == [T + 501 * MS]
    assert result["all"] == [T + 500 * MS]


@pytest.mark.parametrize("key", [None, "", "other"])
def test_time_only_ignores_nonmatching_session(key):
    result = run(visit(500 * MS, session=key), [poll(501 * MS)])
    assert result["only_time"] == [T + 500 * MS]
    assert not result["external"] and result["unresolved"] == [T + 501 * MS]


def test_timestamped_platform_line_only_skipped_at_frontend():
    line = f"{BASE}Z env platform is either empty or invalid"
    assert run([line], [])["all"] == []
    with pytest.raises(ValueError):
        run([], [line])


@pytest.mark.parametrize("tol", [0, 1, 10.0, True, "50", 101])
def test_tolerance_fixed_before_matching(tol):
    with pytest.raises(ValueError):
        run([], [], tol)


@pytest.mark.parametrize(
    "line",
    [
        "no timestamp {}",
        f"{BASE}Z {{bad",
        f'{BASE}Z {{"a":1,"a":2}}',
        poll(500 * MS, ms=True),
        poll(500 * MS, ms=-1),
    ],
)
def test_reject_corrupted_checks(line):
    with pytest.raises(ValueError):
        run([], [line])
