"""Paired, synthetic frontend load. No trace reader or selection policy.

BASE is the start of the monitor poll. The stream uses container milliseconds
relative to BASE, while the JSON timestamp comes from the application clock.
A query sees at most the stream through seconds + delay. Presence in the poll
does not guarantee retention in the query source, or vice versa.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from random import Random
from uuid import UUID

from scripts.log_window_repro import BASE

_MS = "http.resp.took_ms"
_ID = "http.req.id"
_CHECKOUT = ("POST", "/cart/checkout")
_BROWSE = (("GET", "/"), ("GET", "/cart"), ("POST", "/cart"), ("GET", "/product/ABC123"))


@dataclass(frozen=True)
class _Load:
    shape: str
    seconds: int
    delay: int
    limit: int
    skew_ms: int
    capture: str


# Include both recoverable queries and cases for which even an unlimited
# display budget cannot distinguish the two populations.
_LOADS = (
    _Load("steady", 90, 0, 500, 0, "intact"),
    _Load("waves", 120, 4, 100, -85, "intact"),
    _Load("front", 75, 28, 60, -1200, "rotation"),
    _Load("back", 105, 7, 24, 350, "replay"),
    _Load("steady", 150, 12, 200, 1500, "holes"),
    _Load("waves", 90, 0, 40, 0, "collision"),
    _Load("front", 180, 40, 120, -250, "loss"),
    _Load("back", 120, 16, 75, 800, "mismatch"),
)


def _token(rng):
    return str(UUID(int=rng.getrandbits(128), version=4))


def _session(rng):
    # The monitor reserves one UUID prefix for non-user probes.
    while True:
        value = _token(rng)
        if not value.startswith("b05e0001-"):
            return value


def _row(rng, at, skew, session, route, duration):
    stamp = BASE + timedelta(milliseconds=at + skew)
    return {
        "message": "request complete",
        _ID: _token(rng),
        "session": session,
        "http.req.method": route[0],
        "http.req.path": route[1],
        "http.resp.status": 500 if rng.random() < 0.012 else 200,
        _MS: duration,
        "timestamp": stamp.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
    }


def _arrivals(rng, load, n):
    span = load.seconds * 1000

    def instant():
        if load.shape == "waves":
            # Short synchronized bursts, with several requests in a millisecond.
            return rng.randrange(load.seconds // 5) * 5000 + rng.randrange(20)
        if load.shape == "steady":
            return rng.randrange(span)
        t = int(span * rng.random() ** 3)
        return t if load.shape == "front" else span - 1 - t

    return sorted(instant() for _ in range(n))


def _poll(rng, load, sessions):
    n, orders = rng.randint(300, 480), rng.randint(10, 25)
    indices = rng.sample(range(n), orders + 1)
    checkout, other = indices[:-1], indices[-1]
    pivot = checkout[0]

    # The changed order remains between all fast orders and the other slow
    # orders, strictly away from both central ranks, even for even counts.
    slow = rng.choice((orders, orders - orders // 3, orders // 3))
    durations = {i: rng.randint(230, 420) for i in checkout[:slow]}
    durations.update({i: rng.randint(55, 145) for i in checkout[slow:]})
    durations[pivot] = rng.choice((180, rng.randint(181, 222)))

    rows = []
    for i, at in enumerate(_arrivals(rng, load, n)):
        if i in durations:
            route, duration = _CHECKOUT, durations[i]
        else:
            route = rng.choice(_BROWSE)
            # Many non-orders compete just below the cutoff.
            duration = rng.randint(150, 179) if rng.random() < 0.23 else rng.randint(4, 88)
            if i == other:
                duration = rng.choice((179, rng.randint(150, 178)))
        rows.append((at, _row(rng, at, load.skew_ms, rng.choice(sessions), route, duration)))
    return rows, (pivot, other)


def _capture(rng, load, rows, swap, sessions):
    stream = []
    stop = load.seconds * 1000
    mode = load.capture
    # The same application continues before and after the poll. Both orders
    # and other slow routes can crowd the query outside the monitor interval.
    for start, end in ((-rng.randint(5, 60) * 1000, 0), (stop, stop + load.delay * 1000)):
        if (mode == "rotation" and start < 0) or start == end:
            continue
        for _ in range((end - start) * len(rows) // stop):
            at = rng.randrange(start, end)
            route = _CHECKOUT if rng.random() < 0.06 else rng.choice(_BROWSE)
            duration = rng.randint(180, 350) if rng.random() < 0.16 else rng.randint(6, 130)
            stream.append((at, _row(rng, at, load.skew_ms, rng.choice(sessions), route, duration)))

    # Select extra/mis-sampled rows independently of which member holds the
    # slow duration. Do not alter the swapped records or the original poll.
    sampled = set(rng.sample([i for i in range(len(rows)) if i not in swap], 7))
    for i, (at, row) in enumerate(rows):
        if mode == "rotation" and at < stop // 4:
            continue
        if (mode == "loss" and i in swap) or (mode == "holes" and rng.random() < 0.12):
            continue
        if i in sampled:
            if mode == "replay":
                stream.append((at, row))
            if mode in ("collision", "mismatch"):
                stream.append((at, {**row, "session": _session(rng)}))
                if mode == "mismatch":
                    continue
        stream.append((at, row))
    return sorted(stream, key=lambda item: item[0])


def _balance_status(rows, swap):
    """Move one 500 off the exchange when just one member is an error.

    Keep the failure on the same route in both worlds. Do not draw new
    random numbers or move any arrival, ID or retained stream position.
    """
    order, browse = swap
    status = "http.resp.status"
    failed = [i for i in swap if rows[i][1][status] == 500]
    if len(failed) != 1:
        return
    src = failed[0]
    at, error = rows[src]
    route = ("http.req.method", "http.req.path")
    candidates = (
        (abs(t - at), i)
        for i, (t, event) in enumerate(rows)
        if i not in (order, browse) and event[status] == 200 and all(event[k] == error[k] for k in route)
    )
    _, dest = min(candidates)
    error[status], rows[dest][1][status] = 200, 500


def _pair(rng, load, *, original):
    sessions = [_session(rng) for _ in range(rng.randint(45, 115))]
    rows, swap = _poll(rng, load, sessions)
    if not original:
        _balance_status(rows, swap)
    stream = _capture(rng, load, rows, swap, sessions)
    left, right = (rows[i][1] for i in swap)
    exchange = {left[_ID]: right[_MS], right[_ID]: left[_MS]}

    def world(changes):
        def copy(row):
            return {**row, _MS: changes.get(row[_ID], row[_MS])}

        return {
            "poll": [copy(row) for _, row in rows],
            "stream": [(at, copy(row)) for at, row in stream],
            "seconds": load.seconds,
            "delay": load.delay,
            "limit": load.limit,
        }

    pair = [world({}), world(exchange)]
    rng.shuffle(pair)
    return pair


def fixtures(seed=271828, pairs=8, *, original=False) -> dict[str, dict]:
    """Return adjacent, randomly oriented pairs under opaque labels.

    Generating more pairs preserves the existing prefix. Each block of eight
    includes every load profile. Neither keys nor row IDs encode a label.
    """
    if type(pairs) is not int or pairs < 1:
        raise ValueError("pairs must be a positive integer")
    rng = Random(seed)
    loads = list(_LOADS)
    result = {}
    for i in range(pairs):
        if i % len(loads) == 0:
            rng.shuffle(loads)
        for world in _pair(Random(rng.getrandbits(128)), loads[i % len(loads)], original=original):
            result[f"{rng.getrandbits(96):024x}"] = world
    return result
