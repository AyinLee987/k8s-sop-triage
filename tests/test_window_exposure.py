"""Actual monitor parser, mocked final polls. The diagnostic must not change sample membership."""

import json
from types import SimpleNamespace

import pytest

from triage import remediate, window_exposure

START = "2026-01-01T00:00:00.100000000Z"
TOOK = "http.resp.took_ms"
ID = "http.req.id"


def complete(i, ms=200, end=200, code=302, path="/cart"):
    return {
        "message": "request complete",
        ID: f"synthetic-{i}",
        "session": "local-PRIVATE",
        "http.req.method": "POST",
        "http.req.path": path,
        "http.resp.status": code,
        TOOK: ms,
        "timestamp": f"2026-01-01T00:00:00.{end:03d}Z",
    }


def body(rows):
    return "\n".join(json.dumps(r, allow_nan=False) for r in rows)


def observe(polls, *, since=START, extended=True):
    calls = []
    sleeps = []

    def read(args, timeout):
        calls.append((tuple(args), timeout))
        data = polls[len(calls) - 1]
        return SimpleNamespace(ok=data is not None, stdout=body(data) if data else "")

    opts = {"min_seconds": 0, "max_seconds": 15 * (len(polls) - 1), "sleep": sleeps.append}
    client = SimpleNamespace(_run=read)
    if extended:
        stats, view = window_exposure.observe(client, since, **opts)
    else:
        stats = remediate.observe(client, since, **opts)
        view = None
    return stats, view, calls, sleeps


def test_last_poll_only_and_privacy():
    first = complete(1)
    polls = [[first], [first, first, complete(2, 220, 512), complete(3, 181, 200, 500)]]
    before, _, calls, delay = observe(polls, extended=False)
    after, diagnosis, reads, sleeps = observe(polls)
    assert calls == reads and len(reads) == 2 and sleeps == delay == [15]
    assert before == after and after["requests"] == 3 and after["duplicate_requests"] == 1
    assert remediate.describe(before, checkout=True) == remediate.describe(after, checkout=True)
    raw = json.dumps(diagnosis)
    assert not any(token in raw for token in ("2026", "synthetic", "PRIVATE", "/cart"))
    for label, earlier in (("nominal", 181), ("sensitivity", 171)):
        profile = diagnosis[label]
        assert profile["requests"]["inside"] == 1
        assert profile["requests"]["crossing"] == profile["slow"]["crossing"] == 2
        assert profile["slow_needs_before"] == 2
        assert profile["slow_non_error_needs_before"] == profile["slow_non_error"]["crossing"] == 1
        assert profile["sum_before_min_ms"] == earlier


def test_uncertain_and_missing_stay_in_denominator():
    absent = complete(2)
    del absent["timestamp"]
    opaque = complete(3)
    del opaque[ID]
    exact = complete(4, 180, 280)
    early = complete(5, 180, 80)
    s, view, _, _ = observe(
        [[complete(1), absent, opaque, exact, early, complete(6, "180"), complete(7, 180.0)]]
    )
    assert s["requests"] == s["slow_180ms"] == 7
    assert view["nominal"]["requests"] == {
        "crossing": 1,
        "inside": 0,
        "uncertain": 1,
        "no_id": 1,
        "no_clock": 1,
        "early": 1,
        "duration_unknown": 2,
    }
    assert view["nominal"]["slow_needs_before"] == 1


def test_timezones_and_application_timestamp_prior_to_cutoff():
    rows = [complete(1, end=99), complete(2, end=105), complete(3, end=100), complete(4, end=305)]
    _, x, _, _ = observe([rows])
    _, y, _, _ = observe([rows], since="2026-01-01T08:00:00.1+08:00")
    assert x == y
    assert x["nominal"]["requests"]["early"] == 1 and x["nominal"]["requests"]["crossing"] == 2
    assert x["sensitivity"]["requests"]["early"] == 0 and x["sensitivity"]["requests"]["uncertain"] == 3


@pytest.mark.parametrize("bad_duration", [200.0, "200", "200.0000000000000000000000000001"])
@pytest.mark.parametrize("reverse", [False, True])
def test_every_identical_copy_needs_original_integer(bad_duration, reverse):
    page = [complete(1), complete(1, bad_duration)]
    if reverse:
        page.reverse()
    s, view, _, _ = observe([page])
    assert s["requests"] == 1 and s["duplicate_requests"] == 1
    assert view["nominal"]["requests"]["duration_unknown"] == 1


def test_float_collapse_cannot_create_a_verified_integer():
    _, view, _, _ = observe([[complete(1, 2**53 + 1)]])
    assert view["nominal"]["requests"]["duration_unknown"] == 1


def test_probe_ambient_health_and_noncompletion_do_not_disqualify_user():
    excluded = [
        dict(complete(1, 1000.0), session=next(iter(remediate.AMBIENT_SESSIONS))),
        dict(complete(1, 1234.0), session=remediate.PROBE_SESSION_PREFIX + "example"),
        complete(2, 200.0, path="/_healthz"),
        dict(complete(1, 1.0), message="request started"),
    ]
    s, view, _, _ = observe([[*excluded, complete(1)]])
    assert s["requests"] == 1 and s["excluded_health_lines"] == 1
    assert view["nominal"]["requests"]["crossing"] == 1


def test_missing_real_since_does_not_substitute_observation_seconds():
    for bad in ("", "2026-01-01T00:00:00", "2026-01-01T00:00:00-00:00", "not-time"):
        s, view, calls, sleeps = observe([[complete(1)]], since=bad)
        assert s["requests"] == 1 and view is None and len(calls) == 1 and sleeps == []


@pytest.mark.parametrize(
    "polls",
    [
        [None],
        [[]],
        [[complete(1), complete(1, 201)]],
        [[complete(1)], [complete(2)]],
        [[complete(1), complete(1, 201)], [complete(1)]],
        [[dict(complete(1), timestamp="broken")]],
    ],
)
def test_unreliable_observation_is_not_published(polls):
    before, _, reads, waited = observe(polls, extended=False)
    s, view, calls, sleeps = observe(polls)
    assert (s, calls, sleeps) == (before, reads, waited)
    assert view is None


def test_optional_failure_does_not_retry_or_change_output(monkeypatch):
    def failed(*args):
        raise RuntimeError("synthetic")

    monkeypatch.setattr(window_exposure, "capture", failed)
    expected = observe([[complete(1)]], extended=False)
    assert observe([[complete(1)]]) == expected


def test_snapshot_must_match_callback_and_duplicate_count():
    data = [complete(1), complete(2)]
    s, _, _, _ = observe([data])
    text = body(data)
    rows = remediate._window(text)[0]
    assert window_exposure.capture(s, rows, text)
    assert window_exposure.capture(s, rows, body([data[0], *data])) is None
    assert window_exposure.capture(s, rows, body([data[0], complete(3)])) is None
    assert window_exposure.capture(s, rows, text + "\n{") is None
    assert window_exposure.capture(s, rows[1:], text) is None
    assert window_exposure.capture(s, rows, "") is None
    assert window_exposure.capture(s, rows, 42) is None
