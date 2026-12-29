"""R201. Replay a single frontend's timestamped capture without exporting log text.

Match a prefix from the exact --since-time boundary against the original
collector's full vector of user counters. A compatible prefix is not a receipt
or a guarantee of complete logs. The rounded seconds field is not a cutoff.
Each request is counted at its completion. Signals require a same-request
join, not just a nearby clock. Unlinked lines are retained separately.

Message shapes follow microservices-demo cd1cb59f src/frontend/{handlers,rpc}.go.
An unavailable RPC need not be fast. under_100ms is the complete page's time.
No warning or HTTP code measures the actual rendered contents of the response.
"""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import pairwise

from triage import card_refusal, remediate, traffic_scope
from triage.frontend_events import RPC_CODES, ambiguous_ids, frontend_source
from triage.holmes_io import parse_object
from triage.kube import KubeResult
from triage.log_time import timestamp_ns
from triage.observation_stats import current

_AD = "failed to retrieve ads"
_REC = "failed to get product recommendations"
_ERR = "request error"
_DONE = "request complete"
_SIGNALS = (
    "ad_timeout",
    "ad_refused",
    "ad_unavailable_other",
    "ad_other",
    "catalog_error",
    "catalog_detail_warning",
)
_CATALOG = re.compile(r"could not retrieve product(?:s| #[A-Za-z0-9_-]+)?: ")
_RECOMMENDED = re.compile(
    r"failed to get recommended product info \(#[A-Za-z0-9_-]+\): "
)
_RPC = re.compile(rf"rpc error: code = ({RPC_CODES}) desc = (.+)", re.DOTALL)


def _signal(row):
    message, error = row.get("message"), row.get("error")
    if not isinstance(error, str):
        error = ""
    if message == _AD:
        prefix = "failed to get ads: "
        match = (
            _RPC.fullmatch(error.removeprefix(prefix))
            if error.startswith(prefix)
            else None
        )
        if match and match[1] == "DeadlineExceeded":
            return "ad_timeout"
        if match and match[1] == "Unavailable":
            return (
                "ad_refused"
                if "connection refused" in match[2]
                else "ad_unavailable_other"
            )
        return "ad_other"
    pattern = _CATALOG if message == _ERR else _RECOMMENDED if message == _REC else None
    if (
        pattern
        and (wrapper := pattern.match(error))
        and _RPC.fullmatch(error[wrapper.end() :])
    ):
        return "catalog_error" if message == _ERR else "catalog_detail_warning"
    return None


@dataclass(frozen=True, repr=False)
class _Poll:
    stdout: str

    def _run(self, *_):
        return KubeResult(True, self.stdout)


def _cuts(lines, obs):
    """Use a monotone completion count to limit full counter replays."""
    n = obs["requests"]

    def prefix(stop):
        return "\n".join(lines[:stop])

    def count(stop):
        return len(remediate._window(prefix(stop))[0])

    stops = range(len(lines) + 1)
    lo = bisect_left(stops, n, key=count)
    hi = bisect_right(stops, n, key=count)
    if lo == hi:
        return [], "insufficient_completions"
    cuts = []
    for stop in range(lo, hi):
        repeat = remediate.observe(
            _Poll(prefix(stop)), obs["since"], min_seconds=0, max_seconds=0
        )
        if all(
            obs.get(k) == v
            for k, v in repeat.items()
            if k not in ("seconds", "seconds_basis")
        ):
            cuts.append(stop)
    return cuts, "matched_prefix" if cuts else "counter_mismatch"


def _user(row):
    session = str(row.get("session") or "")
    return not (
        session in remediate.AMBIENT_SESSIONS
        or session.startswith(remediate.PROBE_SESSION_PREFIX)
        or traffic_scope.is_health(row.get("http.req.path"), session)
    )


def _links(lines, *, classify=_signal):
    """Veto reused IDs, missing context or inconsistent clocks across all cuts."""
    done, blocked, notices = {}, set(), defaultdict(list)
    opaque = 0
    for i, line in enumerate(lines):
        try:
            event = parse_object(line)
        except (ValueError, RecursionError):
            blocked.update(ambiguous_ids(line, (_AD, _REC, _ERR, _DONE)))
            opaque += 1
            continue
        key = event.get("http.req.id")
        if type(key) is not str or not key.strip() or key != key.strip():
            key = ""
        if not _user(event):
            if key:
                blocked.add(key)
            continue
        if event.get("message") == _DONE:
            if key in done:
                blocked.add(key)
            done[key] = (i, event)
        elif sig := classify(event):
            # A failed recommendation-detail lookup and a failed ad lookup
            # can belong to the same page. Competing ad records cannot.
            notices[key, event["message"]].append((i, sig, event))

    linked, unmatched = defaultdict(list), []
    for (key, _), events in notices.items():
        if key and key not in blocked and key in done and len(events) == 1:
            i, sig, event = events[0]
            j, completion = done[key]
            if i < j and _match(event, completion):
                linked[key].append((i, sig))
                continue
        unmatched.extend((i, sig) for i, sig, _ in events)
    return linked, unmatched, opaque


def _match(event, completion):
    for row in event, completion:
        if not frontend_source(row, namespace="boutique"):
            return False
        for field in ("http.req.path", "http.req.method", "session"):
            if (
                type(row.get(field)) is not str
                or not row[field]
                or row[field] != event[field]
            ):
                return False
    expected = ("error",) if event["message"] == _ERR else ("warning", "warn")
    if any(
        str(event[k]).lower() not in expected
        for k in ("severity", "level")
        if k in event
    ):
        return False
    try:
        request = remediate._completed(
            completion, completion["http.req.id"], completion["session"]
        )
    except (ValueError, TypeError, OverflowError):
        return False
    if str(event.get("http.resp.status", request.status)) != str(request.status):
        return False
    if event["message"] == _ERR and request.status != 500:
        return False
    at = timestamp_ns(event.get("timestamp"))
    return (
        at is not None
        and request.end_ns is not None
        and card_refusal.within_request(at, request.end_ns, request.took_ms)
    )


def _period(lines, linked, start, *, preceding=()):
    if not lines:
        return None
    rows, _, _, duplicates, invalid, _ = remediate._window(
        "\n".join([*preceding, *lines])
    )
    if preceding:
        # A completion duplicated after the last poll is not another visitor.
        prior, _, _, seen, bad, _ = remediate._window("\n".join(preceding))
        rows = rows[len(prior) :]
        duplicates -= seen
        invalid -= bad
    signals = {
        name: {
            "linked": 0,
            "slow_180ms": 0,
            "http_5xx": 0,
            "http_200": 0,
            "under_100ms": 0,
            "from_left": 0,
        }
        for name in _SIGNALS
    }
    for row in rows:
        for offset, kind in linked.get(row.request_id, ()):
            counts = signals[kind]
            counts["linked"] += 1
            counts["slow_180ms"] += row.took_ms >= 180
            counts["http_5xx"] += row.status >= 500
            counts["http_200"] += row.status == 200
            counts["under_100ms"] += row.took_ms < 100
            counts["from_left"] += offset < start
    return {
        "requests": len(rows),
        "slow_180ms": sum(r.took_ms >= 180 for r in rows),
        "http_5xx": sum(r.status >= 500 for r in rows),
        "duplicate": duplicates,
        "invalid": invalid,
        "signals": signals,
    }


def summarize(
    raw: str, since: str, until: str, obs: dict, *, allow_inversions=False
) -> dict:
    """Return only counts and fixed labels. No identifiers, raw text or wall times.

    before/sample/tail group by the completion line in CRI order. If several
    cuts have identical counters they include the same user completions.
    tail starts at the earliest compatible cut. from_left counts linked signals
    before each segment's start, so for tail it is a lower bound. Unmatched
    signal bounds instead use each notice's own line. If no compatible prefix
    exists, post_start describes the longer capture, never the ticket.
    """
    start, end = timestamp_ns(since), timestamp_ns(until)
    if (
        type(raw) is not str
        or start is None
        or end is None
        or start >= end
        or not current(obs, traffic_scope.SINCE)
        or obs["since"] != since
        or not remediate.reliable_observation(obs)
    ):
        raise ValueError("invalid frontend replay contract")
    lines = []
    stamps = []
    for row in raw.splitlines():
        stamp, space, text = row.partition(" ")
        at = timestamp_ns(stamp)
        if not space or at is None or at > end:
            raise ValueError("invalid frontend capture order or bounds")
        stamps.append(at)
        lines.append(text)
    drops = [a - b for a, b in pairwise(stamps) if a > b]
    if drops and not allow_inversions:
        raise ValueError("invalid frontend capture order or bounds")
    # Never reorder entries. The since-time filter must still select a suffix.
    left = next((i for i, at in enumerate(stamps) if at >= start), len(stamps))
    if any(at < start for at in stamps[left:]):
        raise ValueError("noncontiguous sample window")
    cuts, reason = _cuts(lines[left:], obs)
    low, high = (left + min(cuts), left + max(cuts)) if cuts else (left, len(lines))
    linked, unmatched, opaque = _links(lines)

    def missed(a, b):
        return dict(Counter(sig for i, sig in unmatched if a <= i < b))

    return {
        "alignment": {
            "status": reason,
            "inversions": len(drops),
            "max_drop_ns": max(drops, default=0),
            "lines": len(stamps),
            "pre_lines": left,
            "cuts": len(cuts),
            "sample_requests": obs["requests"],
            "compatible_requests": [obs["requests"]] * 2
            if cuts
            else [0, obs["requests"]],
            "opaque_lines": opaque,
            "ambiguous_lines": high - low,
        },
        "before": _period(lines[:left], linked, 0),
        "sample": _period(lines[left:low], linked, left) if cuts else None,
        "tail": _period(lines[low:], linked, low, preceding=lines[left:low])
        if cuts
        else None,
        "post_start": None if cuts else _period(lines[left:], linked, left),
        "unmatched": {
            "before": missed(0, left),
            "sample_min": missed(left, low),
            "sample_max": missed(left, high),
            "tail_min": missed(high, len(lines)),
            "tail_max": missed(low, len(lines)),
        },
    }


def nominal_window(raw, obs):
    """Post hoc check of a worker's stated whole-second interval. Not a replacement poll."""
    import statistics

    start = timestamp_ns(obs["since"])
    valid = type(obs["seconds"]) is int and obs["seconds"] > 0 and start is not None
    if not valid:
        raise ValueError("bad nominal bounds")
    limit = start + obs["seconds"] * 10**9
    retained = []
    for line in raw.splitlines():
        stamp, space, value = line.partition(" ")
        when = timestamp_ns(stamp)
        if not space or when is None:
            raise ValueError("missing capture time")
        if start <= when < limit:
            retained.append(value)
    rows = remediate._window("\n".join(retained))[0]
    orders = [q.took_ms for q in rows if q.path == remediate.CHECKOUT]
    return {
        "seconds": obs["seconds"],
        "requests": len(rows),
        "slow_180ms": sum(x.took_ms >= 180 for x in rows),
        "http_5xx": sum(x.status >= 500 for x in rows),
        "checkout": len(orders),
        "checkout_p50_ms": statistics.median(orders) if orders else None,
    }
