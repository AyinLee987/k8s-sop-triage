"""Estimate how much of a completion sample could have started before --since-time.

Only the final, already-read frontend poll is used. No Kubernetes calls, identifiers,
or raw timestamps in the projection. Timing conclusions depend on the stated clocks.
"""

from __future__ import annotations

from collections import Counter
from io import StringIO

from triage import remediate, route_snapshot, traffic_scope
from triage.holmes_io import parse_object
from triage.log_time import timestamp_ns

MS = 1_000_000
SLOW = 180
TRIAL_NS = 5 * MS
KINDS = ("early", "uncertain", "crossing", "inside", "no_id", "no_clock", "duration_unknown")


def classify(elapsed_ns, duration_ms, slack_ns=0):
    """Conditional on the application end timestamp and an integer truncated duration.

    The possible timer endpoints are [elapsed-slack, elapsed+slack]. The duration
    is at least m milliseconds and strictly less than m+1 milliseconds.
    """
    if (
        type(elapsed_ns) is not int
        or type(duration_ms) is not int
        or not 0 <= duration_ms < 2**63
        or type(slack_ns) is not int
        or slack_ns < 0
    ):
        raise ValueError("invalid clock evidence")
    earliest, latest = elapsed_ns - slack_ns, elapsed_ns + slack_ns
    if latest < 0:
        return "early", False
    if earliest < 0:
        return "uncertain", False
    if latest < duration_ms * MS:
        return "crossing", duration_ms >= SLOW and latest < SLOW * MS
    if earliest >= (duration_ms + 1) * MS - 1:
        return "inside", False
    return "uncertain", False


def _verified_integers(body, rows):
    """The regular parser accepts floats and decimal strings. Require the original integer in every copy."""
    available = {r.request_id: r for r in rows if r.request_id and r.request_id.isprintable()}
    exact = {}
    for i, line in enumerate(StringIO(body), 1):
        if i > 100_000 or len(line) > 65536:
            raise ValueError("oversize poll")
        if not line.strip() or line in route_snapshot.PLATFORM_LINES:
            continue
        obj = parse_object(line)
        if obj.get("message") != "request complete":
            continue
        session = obj.get("session", "")
        if type(session) is not str:
            raise ValueError("invalid session")
        if (
            session in remediate.AMBIENT_SESSIONS
            or session.startswith(remediate.PROBE_SESSION_PREFIX)
            or traffic_scope.is_health(obj.get("http.req.path"), session)
        ):
            continue
        req = obj.get("http.req.id")
        if req not in available:
            continue
        measured = obj.get("http.resp.took_ms")
        if type(measured) is not int or measured != available[req].took_ms:
            exact[req] = None
        else:
            exact.setdefault(req, measured)
    return exact


def _profile(rows, exact, cutoff, slack):
    kinds = Counter()
    slow = Counter()
    non_error = Counter()
    need = healthy = prior = 0
    for row in rows:
        depends = False
        ms = exact.get(row.request_id)
        if not row.request_id or not row.request_id.isprintable():
            kind = "no_id"
        elif row.end_ns is None:
            kind = "no_clock"
        elif ms is None:
            kind = "duration_unknown"
        else:
            elapsed = row.end_ns - cutoff
            kind, depends = classify(elapsed, ms, slack)
            if kind == "crossing":
                prior += ms * MS - elapsed - slack
        kinds[kind] += 1
        if row.took_ms >= SLOW:
            slow[kind] += 1
            if depends:
                need += 1
            if row.status < (300 if row.path == remediate.CHECKOUT else 400):
                non_error[kind] += 1
                if depends:
                    healthy += 1
    return {
        "slack_ns": slack,
        "requests": {k: kinds[k] for k in KINDS},
        "slow": {k: slow[k] for k in KINDS},
        "slow_non_error": {k: non_error[k] for k in KINDS},
        "slow_needs_before": need,
        "slow_non_error_needs_before": healthy,
        "sum_before_min_ms": prior // MS,
    }


def _inspect(stats, rows, body):
    if (
        type(stats) is not dict
        or not remediate.reliable_observation(stats)
        or stats.get("observation_revision") != traffic_scope.OBSERVATION_REVISION
        or type(rows) not in (tuple, list)
        or len(rows) != stats["requests"]
        or len(rows) > route_snapshot.MAX_REQUESTS
        or type(body) is not str
        or not 0 < len(body) <= route_snapshot.MAX_BYTES
    ):
        return None
    cutoff = timestamp_ns(stats.get("since"))
    if cutoff is None:
        return None
    # Reparse locally. No changes to rejection accounting across polls.
    original, _, _, copies, invalid, health = remediate._window(body)
    if (
        invalid
        or original != list(rows)
        or copies != stats["duplicate_requests"]
        or health != stats["excluded_health_lines"]
        or any(type(r) is not remediate._Request for r in rows)
        or sum(r.status >= 500 for r in rows) != stats["http_500"]
    ):
        return None
    exact = _verified_integers(body, rows)
    base = _profile(rows, exact, cutoff, 0)
    wider = _profile(rows, exact, cutoff, TRIAL_NS)
    if (
        sum(base["slow"].values()) != stats["slow_180ms"]
        or sum(base["slow_non_error"].values()) != stats["slow_non_error"]
    ):
        return None
    return {"version": 1, "nominal": base, "sensitivity": wider}


def capture(stats, rows, body):
    """An unavailable projection must not turn a valid monitor poll into a retry."""
    try:
        return _inspect(stats, rows, body)
    except (KeyError, TypeError, ValueError, RecursionError, OverflowError):
        return None


def observe(lc, since, **kwargs):
    """Opt in using the standard observation callback. Preserve the observation verbatim."""
    projection = None

    def collect(stats, rows, body):
        nonlocal projection
        try:
            projection = capture(stats, rows, body)
        except Exception:  # noqa: BLE001 - optional local diagnostic, no second read
            projection = None

    result = remediate.observe(lc, since, on_sample=collect, **kwargs)
    return result, projection
