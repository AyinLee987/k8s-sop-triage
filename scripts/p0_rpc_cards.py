"""Read-only, label-free card projection for the archived RPC query trial."""

from bisect import bisect_left, bisect_right
from decimal import Decimal
from hashlib import sha256
from itertools import pairwise
from math import isfinite

from experiments.business import currency_overlap

# The same archived observations as tests/test_currency_overlap.py.
_SAMPLE = "39b123a115b203916c699a620ed74046027707c735a10cabbbb0c8819d899475"


def _require(condition):
    if not condition:
        raise ValueError("inconsistent archived RPC timing or coverage")


def _ms(value):
    _require(type(value) in (float, int) and -10000 < value < 10000 and isfinite(value))
    return float(value)


def _request(request, key):
    _require(isinstance(request, dict) and request.get("key") == key)
    times = {field: _ms(request.get(field)) for field in ("send", "done", "elapsed")}
    _require(times["done"] > times["send"] >= 0 and times["elapsed"] > 0)
    _require(80 <= times["send"] <= 140 if key == "direct" else times["send"] < 30)
    # The recorder rounded each field independently. Keep the recorded elapsed
    # value, rather than deriving it from the rounded endpoints.
    send, done, elapsed = (Decimal(str(v)) for v in times.values())
    _require(abs(done - send - elapsed) < Decimal("0.002"))
    return times


def project(row):
    """Return a fresh observation and three separately selectable cards.

    No mode, interference zone, server measurements or prior trial labels are
    used. The card timestamps and the broad peak are different measurements.
    """
    _require(isinstance(row, dict) and row.get("probe") == "direct")
    _require(isinstance(row.get("pair"), list) and len(row["pair"]) == 2)
    calls = [_request(r, key) for r, key in zip(row["pair"], ("a", "b"), strict=True)]
    direct = _request(row.get("check"), "direct")
    peak = _ms(row.get("early"))
    _require(peak >= 0)
    _require(
        isinstance(row.get("callbacks"), list) and type(row.get("recorded")) is int
    )
    ticks = [_ms(t) for t in row["callbacks"]]
    _require(len(ticks) == row["recorded"] and len(ticks) >= 2)
    _require(all(a < b for a, b in pairwise(ticks)))
    _require(ticks[0] < 0 and ticks[-1] > max(c["done"] for c in [*calls, direct]))

    # Count by the end of each gap over the full capture, including intervals
    # that straddle zero or end after both primary requests have completed.
    new_gap = any(
        b > 0 and Decimal(str(b)) - Decimal(str(a)) >= 100 for a, b in pairwise(ticks)
    )
    lo = max(c["send"] for c in calls)
    hi = min(c["done"] for c in calls)
    callbacks = None
    if lo < hi:
        left = bisect_right(ticks, lo) - 1
        right = bisect_left(ticks, hi)
        callbacks = ticks[left : right + 1]
    return {"pair": calls, "new_gap": new_gap}, {
        "direct": direct,
        "callbacks": callbacks,
        "peak": peak,
    }


def _rows():
    archived = currency_overlap.SAMPLE.read_bytes().replace(b"\r\n", b"\n")
    _require(sha256(archived).hexdigest() == _SAMPLE)
    # The source verifier checks source order, probe identities, clocks and
    # the uninterrupted timer record across all three interference windows.
    rows = currency_overlap.read_record()["rows"]
    _require(len(rows) == 36)
    return rows


def inputs():
    """The 36 observations in archive order. Reveal only requested cards."""
    return [project(row) for row in _rows()]


def truth():
    """For offline verification only, after reachability has been frozen."""
    from experiments.business.currency_recheck import ROWS

    modes = {"ok": "H", "relay": "R", "block": "B", "queue": "Q"}
    rows = _rows()
    _require(len(ROWS) == len(set(ROWS)) == 8)
    _require(all(type(i) is int and 0 <= i < len(rows) for i in ROWS))
    return [
        {"mode": modes[r["mode"]], "zone": r["zone"], "prior": i in ROWS}
        for i, r in enumerate(rows)
    ]
