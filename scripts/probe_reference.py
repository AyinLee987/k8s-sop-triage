"""Identify the fixed external checker without using any known session identifier.

The saved source has one independent checker, with the same cookie used for
GET / and GET /_healthz. Calibrate on successful home visits only. Reject an
ambiguous calibration instead of assigning a missing poll to a local probe.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from typing import NamedTuple

from triage.log_time import timestamp_ns

_HEALTH = "/_healthz"
_MS = 1_000_000


class _Visit(NamedTuple):
    path: str
    started: int
    ended: int
    session: str | None


class _Poll(NamedTuple):
    path: str
    ended: int
    took_ms: int


def _require(ok):
    if not ok:
        raise ValueError("invalid probe reference")


def _object(pairs):
    data = dict(pairs)
    _require(len(data) == len(pairs))
    return data


def _rows(text, *, allow_platform=False):
    _require(isinstance(text, str))
    for line in text.splitlines():
        stamp, space, raw = line.partition(" ")
        t = timestamp_ns(stamp)
        _require(space and t is not None)
        if allow_platform and raw == "env platform is either empty or invalid":
            continue
        row = json.loads(raw, object_pairs_hook=_object)
        _require(isinstance(row, dict))
        yield t, row


def _visits(front):
    starts = []
    by_id = defaultdict(list)
    for t, row in _rows(front, allow_platform=True):
        if row.get("message") not in ("request started", "request complete"):
            continue
        if row["message"] == "request started" and row.get("http.req.path") == _HEALTH:
            starts.append(t)
        key = row.get("http.req.id")
        if isinstance(key, str) and key and key == key.strip():
            by_id[key].append((t, row))
    visits = []
    for records in by_id.values():
        if len(records) != 2:
            continue
        ((start, a), (end, b)) = sorted(records, key=lambda p: p[0])
        path = a.get("http.req.path")
        if (
            a["message"] != "request started"
            or b["message"] != "request complete"
            or path not in ("/", _HEALTH)
            or b.get("http.req.path") != path
            or a.get("http.req.method") != "GET"
            or b.get("http.req.method") != "GET"
            or type(b.get("http.resp.status")) is not int
            or b["http.resp.status"] != 200
        ):
            continue
        session = a.get("session")
        if not (
            isinstance(session, str)
            and session.strip()
            and session == session.strip()
            and b.get("session") == session
        ):
            session = None
        visits.append(_Visit(path, start, end, session))
    return sorted(starts), visits


def _polls(uptime):
    polls = []
    for t, row in _rows(uptime):
        if (
            row.get("logger") != "uptime-checker"
            or row.get("message") != "synthetic check"
            or row.get("target") != "frontend"
            or row.get("path") not in ("/", _HEALTH)
            or row.get("status") != 200
        ):
            continue
        _require(
            type(row["status"]) is int
            and type(row.get("took_ms")) is int
            and row["took_ms"] >= 0
        )
        polls.append(_Poll(row["path"], t, row["took_ms"]))
    return sorted(polls, key=lambda p: p.ended)


def _matches(checks, visits, tolerance_ms):
    # The checker floors its elapsed milliseconds before writing the log.
    candidates = []
    for poll in checks:
        lo = poll.ended - (poll.took_ms + 1 + tolerance_ms) * _MS
        hi = poll.ended + tolerance_ms * _MS
        candidates.append(
            [
                i
                for i, visit in enumerate(visits)
                if visit.path == poll.path and lo <= visit.started <= visit.ended <= hi
            ]
        )
    return candidates


def _unique(candidates):
    counts = Counter(i for group in candidates for i in group)
    return [
        group[0] if len(group) == 1 and counts[group[0]] == 1 else None
        for group in candidates
    ]


def _calibrate(candidates, visits):
    # A coincident home-page hit by another shopper is allowed. The checker
    # must account for every successful home tick by one consistent session.
    if len(candidates) < 2:
        return None
    common = set.intersection(
        *({visits[i].session for i in group} for group in candidates)
    )
    common.discard(None)
    if len(common) != 1:
        return None
    session = common.pop()
    fixed = [[i for i in group if visits[i].session == session] for group in candidates]
    return session if None not in _unique(fixed) else None


def identify(front: str, uptime: str, tolerance_ms: int) -> dict:
    """All times are kubectl outer timestamps in integer nanoseconds.

    Return start times for frontend observations and end times for unresolved
    checker polls. Time-only and fixed-session matching are independent.
    """
    _require(type(tolerance_ms) is int and tolerance_ms in (10, 50, 100))
    starts, visits = _visits(front)
    checks = _polls(uptime)
    homes = [p for p in checks if p.path == "/"]
    health = [p for p in checks if p.path == _HEALTH]
    session = _calibrate(_matches(homes, visits, tolerance_ms), visits)
    candidates = _matches(health, visits, tolerance_ms)
    exact = _unique(
        [
            [i for i in group if session is not None and visits[i].session == session]
            for group in candidates
        ]
    )
    return {
        "all": starts,
        "external": sorted(visits[i].started for i in exact if i is not None),
        "only_time": sorted(
            visits[i].started for i in _unique(candidates) if i is not None
        ),
        "unresolved": [
            p.ended for p, i in zip(health, exact, strict=True) if i is None
        ],
        "home_polls": len(homes),
        "health_polls": len(health),
        "calibrated": session is not None,
    }
