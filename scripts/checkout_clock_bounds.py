"""R151 conservative bounds for the pre-payment interval of serial checkouts.

The RPC timer covers the whole call. It checks the log envelope but never
replaces the interval from PlaceOrder to the payment confirmation.
"""

LIMIT = 20_000_000
THRESHOLD = 100_000_000


def _integers(values, size):
    return (
        type(values) is list
        and len(values) == size
        and all(type(v) is int for v in values)
    )


def classify(mark: list[int], clock: list[int], elapsed: int) -> dict:
    """Classify one ordered triplet against the two bracketed wall-clock reads."""
    if not _integers(mark, 3) or not _integers(clock, 6):
        raise ValueError("invalid checkout timing fields")
    start, paid, sent = mark
    before, w0, m1, m2, w1, after = clock
    if (
        type(elapsed) is not int
        or elapsed <= 0
        or m2 - m1 != elapsed
        or not 0 <= before <= m1
        or after < 0
    ):
        raise ValueError("invalid monotonic RPC timing")

    # The shortest possible monotonic span between the wall reads is m2 - m1.
    # The longest is m3 - m0. Neither bound excludes a jump and reversal inside.
    shift_max = w1 - w0 - elapsed
    shift_min = shift_max - before - after
    gap = paid - start
    reasons = []
    if shift_min < -LIMIT or shift_max > LIMIT:
        reasons.append("clock_shift")
    if not start < paid < sent:
        reasons.append("marker_order")
    if not all(w0 <= t <= w1 for t in mark):
        reasons.append("outside_wall")
    if sent - start > elapsed + LIMIT:
        reasons.append("rpc_envelope")
    if gap - LIMIT <= THRESHOLD < gap + LIMIT:
        reasons.append("threshold")

    return {
        "state": "unknown" if reasons else "slow" if gap > THRESHOLD else "fast",
        "reasons": reasons,
        "shift_min": shift_min,
        "shift_max": shift_max,
        "gap_ns": gap,
    }


def bounds(values: list[dict]) -> dict:
    """Keep all twelve orders. Count unknowns as fast and then as slow."""
    if type(values) is not list or len(values) != 12:
        raise ValueError("expected twelve checkout classifications")
    lower = unknown = 0
    for item in values:
        if (
            type(item) is not dict
            or item.keys() != {"state", "reasons", "shift_min", "shift_max", "gap_ns"}
            or item["state"] not in ("slow", "fast", "unknown")
            or type(item["reasons"]) is not list
            or not all(type(r) is str and r for r in item["reasons"])
            or bool(item["reasons"]) != (item["state"] == "unknown")
            or not all(
                type(item[k]) is int for k in ("shift_min", "shift_max", "gap_ns")
            )
            or item["shift_min"] > item["shift_max"]
        ):
            raise ValueError("invalid checkout classification")
        lower += item["state"] == "slow"
        unknown += item["state"] == "unknown"
    upper = lower + unknown
    return {
        "lower": lower,
        "upper": upper,
        "unknown": unknown,
        "business": "slow" if lower >= 10 else "fast" if upper <= 2 else "undetermined",
    }
