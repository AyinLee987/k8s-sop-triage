"""Bounded HTTP counts for the final successful frontend monitor poll only.

Use the same finite float milliseconds as the monitor, without rounding.
Keep identifiers and paths local to capture. A valid snapshot can establish
consistency with an aggregate, not authenticity or complete log retention.
"""

from __future__ import annotations

import re
from io import StringIO
from itertools import combinations, pairwise
from math import inf, nextafter
from statistics import median

from triage import remediate, traffic_scope
from triage.holmes_io import parse_object

ROUTES = (
    "GET /",
    "GET /product/*",
    "GET /cart",
    "POST /cart",
    "POST /cart/checkout",
    "POST /setCurrency",
    "other",
)
FIELDS = ("n", "min_ms", "max_ms", "eq100", "gt100", "ge180", "ge1000", "s2", "s3", "s4", "s5", "ge180_5xx")
_COUNTS = tuple(k for k in FIELDS if k not in ("min_ms", "max_ms"))
MAX_BYTES = 16 * 1024 * 1024
MAX_REQUESTS = 50_000
_FIXED = {tuple(name.split()): name for name in ROUTES[:-1] if "*" not in name}
_ORDER = "POST /cart/checkout"
# v0.10.3 homeHandler prints this line outside logrus. Match a complete line
# only, so a partial last message or any unrelated text still rejects the page.
_PLATFORM_LINES = ("env platform is either empty or invalid\n", "env platform is either empty or invalid\r\n")
_QUANTILES = (("p50_ms", 0.5), ("p90_ms", 0.9), ("p99_ms", 0.99))
_OVER = nextafter(180, inf)


def eligible(stats):
    """A usable aggregate is necessary for a route receipt, even for a verified zero count."""
    return (
        type(stats) is dict
        and stats.get("observation_revision") == traffic_scope.OBSERVATION_REVISION
        and remediate.reliable_observation(stats)
        and stats["requests"] <= MAX_REQUESTS
        and not stats["legacy_card_rejected"]
    )


def _ranges(row):
    """Return weighted duration intervals, reserving the observed extrema."""
    if (
        type(row) is not dict
        or row.keys() != set(FIELDS)
        or any(type(row[k]) is not int or not 0 <= row[k] <= MAX_REQUESTS for k in _COUNTS)
        or row["n"] != row["s2"] + row["s3"] + row["s4"] + row["s5"]
        or row["eq100"] + row["gt100"] > row["n"]
        or not row["ge1000"] <= row["ge180"] <= row["gt100"]
        or row["ge180_5xx"] > min(row["ge180"], row["s5"])
        or row["ge180"] - row["ge180_5xx"] > row["n"] - row["s5"]
    ):
        return None
    n = row["n"]
    start, end = row["min_ms"], row["max_ms"]
    if not n:
        return [] if start is None and end is None else None
    if (
        any(type(t) not in (int, float) or not 0 <= t < 2**63 or float(t) != t for t in (start, end))
        or start > end
        or (n == 1 and start != end)
    ):
        return None
    # Use representable float endpoints. An unrounded 99.99 may contribute
    # to a rounded global p50 of 100 but cannot contribute to eq100.
    bands = [
        (0, nextafter(100, 0), n - row["eq100"] - row["gt100"]),
        (100, 100, row["eq100"]),
        (nextafter(100, inf), nextafter(180, 0), row["gt100"] - row["ge180"]),
        (180, nextafter(1000, 0), row["ge180"] - row["ge1000"]),
        (1000, 2**63, row["ge1000"]),
    ]
    active = [(lo, hi, count) for lo, hi, count in bands if count]
    if not active[0][0] <= start <= active[0][1] or not active[-1][0] <= end <= active[-1][1]:
        return None
    ranges = [(start, start, 1)]
    if n > 1:
        for i, (lo, hi, count) in enumerate(active):
            rest = count - (i == 0) - (i == len(active) - 1)
            if rest:
                ranges.append((max(lo, start), min(hi, end), rest))
        ranges.append((end, end, 1))
    return ranges


def _rank_range(ranges, index):
    """Select a zero-based rank at both extremes without expanding counts."""

    def pick(edge):
        remaining = index
        for value, count in sorted((r[edge], r[2]) for r in ranges):
            if remaining < count:
                return float(value)
            remaining -= count
        raise ValueError("invalid rank")

    return pick(0), pick(1)


def _with_median(ranges, n, value):
    """Constrain the ordered checkout ranks before mixing them with other routes.

    With an even count neither middle value has to equal the median.
    Bound their sum conservatively, then intersect each rank with the
    range implied by its partner. The two bounds need not be jointly tight.
    """
    left, right = (n - 1) // 2, n // 2
    lo, hi = _rank_range(ranges, left)
    lo2, hi2 = _rank_range(ranges, right)
    if float(value) != value or not (lo + lo2) / 2 <= value <= (hi + hi2) / 2:
        return None
    if left == right:
        middle = [(value, value, 1)]
    else:
        # Move outwards both before doubling (including subnormals) and
        # after subtraction. A rounded mean must not force exact equality.
        low = 2 * nextafter(value, -inf)
        high = 2 * nextafter(value, inf)
        # Test crossing the strict threshold with the actual floating-point
        # mean. Rounded subtraction above can admit a spurious extra ULP.
        if (min(hi, 180) + hi2) / 2 < value:
            lo = max(lo, _OVER)
        if (lo + max(lo2, _OVER)) / 2 > value:
            hi2 = min(hi2, 180)
        middle = [
            (max(lo, nextafter(low - hi2, -inf)), min(hi, value, nextafter(high - lo2, inf)), 1),
            (max(lo2, value, nextafter(low - hi, -inf)), min(hi2, nextafter(high - lo, inf)), 1),
        ]
    constrained = list(middle)
    pos = 0
    for lo, hi, count in ranges:
        stop = pos + count
        before = max(0, min(left, stop) - pos)
        after = max(0, stop - max(pos, right + 1))
        if before:
            constrained.append((lo, min(hi, middle[0][1]), before))
        if after:
            constrained.append((max(lo, middle[-1][0]), hi, after))
        pos = stop
    return constrained if all(lo <= hi for lo, hi, _ in constrained) else None


def _round_band(value):
    """Smallest and largest non-negative binary64 values rounding to this integer."""
    if value > 2**52:
        return (value, value) if float(value) == value else None
    lo, hi = max(0, value - 0.5), value + 0.5
    return (nextafter(lo, inf), nextafter(hi, -inf)) if value % 2 else (lo, hi)


def _groups(spans):
    return spans[_ORDER], [r for label, ranges in spans.items() if label != _ORDER for r in ranges]


def _joint(stats, orders, other):
    """Intersect global rank requirements with the ordered checkout sample.

    Each rank needs enough requests on *both* sides. Credit other routes
    only up to their actual capacity, then constrain the checkout median.
    """
    n, k = stats["requests"], stats["checkout_attempts"]
    bands = {}
    for key, q in _QUANTILES:
        index = int(n * q)
        band = _round_band(stats[key])
        if band is None or bands.setdefault(index, band) != band:
            return None
        low, high = band
        # At most index requests below the band and at least index + 1
        # through it. The remaining requirements apply to checkout ranks.
        below = index - sum(count for _, hi, count in other if hi < low)
        through = index + 1 - sum(count for lo, _, count in other if lo <= high)
        if below < 0 or through > k:
            return None
        clipped = []
        start = 0
        for lo, hi, count in orders:
            stop = start + count
            cuts = sorted({start, stop, *(p for p in (below, through) if start < p < stop)})
            for a, b in pairwise(cuts):
                left = max(lo, low) if a >= below else lo
                right = min(hi, high) if b <= through else hi
                if left > right:
                    return None
                clipped.append((left, right, b - a))
            start = stop
        orders = clipped
    if k:
        orders = _with_median(orders, k, stats["checkout_p50_ms"])
        if orders is None:
            return None
    # One flexible request cannot simultaneously satisfy two distinct
    # ranks. Requests strictly between the bands need their own positions.
    for (i, (_, upper)), (j, (lower, _)) in combinations(bands.items(), 2):
        interior = sum(count for lo, hi, count in orders + other if lo > upper and hi < lower)
        if interior > j - i - 1:
            return None
    return orders


def validate(stats, snapshot) -> bool:
    """Check the schema and conserved counts, including the fixed page contracts."""
    if (
        not eligible(stats)
        or type(snapshot) is not dict
        or snapshot.keys() != {"version", "routes"}
        or type(snapshot["version"]) is not int
        or snapshot["version"] != 1
        or type(routes := snapshot["routes"]) is not dict
        or routes.keys() != set(ROUTES)
    ):
        return False
    spans = {label: _ranges(row) for label, row in routes.items()}
    if any(s is None for s in spans.values()):
        return False
    order = routes[_ORDER]
    total = {k: sum(row[k] for row in routes.values()) for k in _COUNTS}
    if (
        order["n"] != stats["checkout_attempts"]
        or order["s2"] != stats["checkout_succeeded"]
        or order["s5"] != stats["checkout_5xx"]
        or total["n"] != stats["requests"]
        or total["ge180"] != stats["slow_180ms"]
        or total["s5"] != stats["http_500"]
        or total["s4"] - order["s4"] != stats["other_4xx"]
    ):
        return False
    for label, prefix in (("GET /", "home"), ("GET /cart", "cart")):
        if any(routes[label][f"s{k}"] != stats[f"{prefix}_get_{k}xx"] for k in (2, 4, 5)):
            return False
    if _joint(stats, *_groups(spans)) is None:
        return False
    # After removing known slow 5xx responses, 4xx and checkout redirects
    # are the only remaining failures that can account for a slow request.
    low = high = 0
    for label, row in routes.items():
        good = row["s2"] + (0 if label == _ORDER else row["s3"])
        slow = row["ge180"] - row["ge180_5xx"]
        low += max(0, good + slow - (row["n"] - row["s5"]))
        high += min(good, slow)
    return low <= stats["slow_non_error"] <= high


def _same_poll(stats, rows, body):
    """Check every completion against the callback, including exact duplicate counts."""
    expected = {}
    for row in rows:
        if (
            type(row) is not remediate._Request
            or type(row.request_id) is not str
            or not row.request_id.isprintable()
            or not row.request_id.strip()
            or row.request_id != row.request_id.strip()
            or row.request_id in expected
            or not row.session
            or not row.method
            or type(row.end_ns) is not int
            or row.end_ns <= 0
            or type(row.took_ms) not in (float, int)
            or type(row.status) is not int
        ):
            return False
        expected[row.request_id] = row
    seen = set()
    duplicates = health = 0
    for index, line in enumerate(StringIO(body), 1):
        if index > 100_000 or len(line) > 65536:
            return False
        if not line.strip() or line in _PLATFORM_LINES:
            continue
        obj = parse_object(line)
        if obj.get("message") != "request complete":
            continue
        session = obj.get("session", "")
        if type(session) is not str:
            return False
        if session in remediate.AMBIENT_SESSIONS or session.startswith(remediate.PROBE_SESSION_PREFIX):
            continue
        if traffic_scope.is_health(obj.get("http.req.path"), session):
            health += 1
            continue
        req = obj.get("http.req.id")
        if req not in expected or remediate._completed(obj, req, session) != expected[req]:
            return False
        # A large integer can collapse into its neighbour on conversion.
        # Do not certify an exact range after such a loss.
        original = obj["http.resp.took_ms"]
        if type(original) is int and original != expected[req].took_ms:
            return False
        duplicates += req in seen
        seen.add(req)
    return (
        seen == expected.keys()
        and duplicates == stats["duplicate_requests"]
        and health == stats["excluded_health_lines"]
    )


def capture(stats, rows, body) -> dict | None:
    """Return a fixed-size projection or abstain. Never issue a second read."""
    if (
        not eligible(stats)
        or type(rows) not in (list, tuple)
        or len(rows) != stats["requests"]
        or type(body) is not str
        or not 0 < len(body) <= MAX_BYTES
    ):
        return None
    try:
        if len(body.encode("utf-8")) > MAX_BYTES or not _same_poll(stats, rows, body):
            return None
    except (ValueError, TypeError, RecursionError, OverflowError):
        return None

    routes = {label: {**dict.fromkeys(FIELDS, 0), "min_ms": None, "max_ms": None} for label in ROUTES}
    times, orders = [], []
    slow_good = 0
    for row in rows:
        label = _FIXED.get((row.method, row.path), "other")
        if row.method == "GET" and re.fullmatch(r"/product/[A-Z0-9]{10}", row.path):
            label = "GET /product/*"
        ms = float(row.took_ms)
        times.append(ms)
        if label == _ORDER:
            orders.append(ms)
        slow_good += ms >= 180 and row.status < (300 if label == _ORDER else 400)
        counts = routes[label]
        value = int(ms) if ms.is_integer() else ms
        if not counts["n"] or ms < counts["min_ms"]:
            counts["min_ms"] = value
        if not counts["n"] or ms > counts["max_ms"]:
            counts["max_ms"] = value
        counts["n"] += 1
        counts["eq100"] += ms == 100
        counts["gt100"] += ms > 100
        counts["ge180"] += ms >= 180
        counts["ge1000"] += ms >= 1000
        counts[f"s{row.status // 100}"] += 1
        counts["ge180_5xx"] += ms >= 180 and row.status >= 500
    times.sort()
    if (
        any(round(times[int(len(times) * q)]) != stats[key] for key, q in _QUANTILES)
        or (median(orders) if orders else None) != stats["checkout_p50_ms"]
        or slow_good != stats["slow_non_error"]
    ):
        return None
    snapshot = {"version": 1, "routes": routes}
    return snapshot if validate(stats, snapshot) else None


def above_180(stats, routes):
    """Conservative >180 bounds for already validated route rows. Equality is not a displayed column."""
    orders, other = _groups({label: _ranges(row) for label, row in routes.items()})
    return _strict_bounds(stats, orders, other)


def _compact_groups(stats, count):
    """Retain only the 2 x 2 cells visible in a summary with one intersection."""

    def group(total, slow):
        bands = ((0, nextafter(180, 0), total - slow), (180, nextafter(float(2**63), 0), slow))
        return [band for band in bands if band[2]]

    k = stats["checkout_attempts"]
    return group(k, count), group(stats["requests"] - k, stats["slow_180ms"] - count)


def compact_bounds(stats, count):
    """Bound strict counts without access to any unrendered route rows."""
    return _strict_bounds(stats, *_compact_groups(stats, count))


def _strict_bounds(stats, orders, other):
    orders = _joint(stats, orders, other)
    if orders is None:
        return None
    bounds = {}
    for group, ranges, rest in (("checkout", orders, other), ("other", other, orders)):
        low = sum(count for start, _, count in ranges if start > 180)
        high = sum(count for _, end, count in ranges if end > 180)
        for key, q in _QUANTILES:
            value = stats[key]
            if value <= 180:
                continue
            needed = stats["requests"] - int(stats["requests"] * q)
            available = sum(count for _, hi, count in rest if round(hi) >= value)
            # A guaranteed 200 ms request does not fill a 300 ms rank.
            short = sum(count for lo, hi, count in ranges if lo > 180 and round(hi) < value)
            low = max(low, needed - available + short)
        bounds[group] = low, high
    return bounds


def _strict_split(ranges, greater):
    """Fix a group's count >180 while preserving every possible upper rank."""
    need = greater - sum(count for lo, _, count in ranges if lo > 180)
    if need < 0:
        return None
    result = []
    # Every flexible slot starts at 180. Assigning the strict observations
    # to the largest maxima maximizes all upper ranks at once. Lower ranks
    # are unchanged by this choice. Retain checkout order for the median.
    for lo, hi, count in sorted(ranges, key=lambda r: r[1], reverse=True):
        if lo <= 180 < hi:
            take = min(need, count)
            if take:
                result.append((_OVER, hi, take))
            if take < count:
                result.append((180, 180, count - take))
            need -= take
        else:
            result.append((lo, hi, count))
    return None if need else sorted(result)


def strict_compatible(stats, routes, matrix):
    """Check both groups together after validating the table and matrix individually."""
    orders, other = _groups({label: _ranges(row) for label, row in routes.items()})
    return _compatible(stats, matrix, orders, other)


def compact_compatible(stats, count, matrix):
    return _compatible(stats, matrix, *_compact_groups(stats, count))


def _compatible(stats, matrix, orders, other):
    for key, ranges in (("checkout", orders), ("other", other)):
        if sum(count for lo, _, count in ranges if lo < 180) != matrix[key][0]:
            return False
    orders = _strict_split(orders, matrix["checkout"][2])
    other = _strict_split(other, matrix["other"][2])
    return orders is not None and other is not None and _joint(stats, orders, other) is not None
