"""R377. Score the eight preassigned windows using only projected durations."""

from fractions import Fraction
from math import isfinite
from statistics import median

ORDER = "ABBABAAB"
COUNT = 24
THRESHOLD_NS = 25_000_000
MIN_RATE_RATIO = Fraction(7, 10)
OUTER = ("post", "get", "elapsed")
INPUTS = (*OUTER, "add", "read", "recommend")
METRICS = (*INPUTS, "cart", "without_recommend")


def _window(raw, stage):
    if type(raw) is not dict or raw.keys() != {"arm", "rate", "valid", "rows"}:
        raise ValueError(f"invalid window {stage}")
    if raw["arm"] != ORDER[stage - 1] or type(raw["valid"]) is not bool:
        raise ValueError(f"invalid order or validity flag at window {stage}")
    rate, rows = raw["rate"], raw["rows"]
    if (
        type(rate) not in (int, float)
        or (type(rate) is float and not isfinite(rate))
        or rate <= 0
    ):
        raise ValueError(f"invalid background rate at window {stage}")
    if type(rows) is not list or len(rows) > COUNT:
        raise ValueError(f"invalid sample at window {stage}")

    columns = {key: [] for key in METRICS}
    for i, row in enumerate(rows, 1):
        if (
            type(row) is not dict
            or row.keys() != set(INPUTS)
            or any(type(v) is not int or v < 0 for v in row.values())
            or row["post"] + row["get"] != row["elapsed"]
        ):
            raise ValueError(f"invalid timing at window {stage}, operation {i}")
        for key in INPUTS:
            columns[key].append(row[key])
        # Derive both series within each operation, before sorting either.
        columns["cart"].append(row["add"] + row["read"])
        columns["without_recommend"].append(row["elapsed"] - row["recommend"])

    n = len(rows)
    return {
        "stage": stage,
        "arm": raw["arm"],
        "valid": raw["valid"] and n == COUNT,
        "rate": rate,
        "n": n,
        "median_ns": {k: median(v) for k, v in columns.items()} if n else None,
        "p95_ns": (
            {k: sorted(v)[(95 * n - 1) // 100] for k, v in columns.items()}
            if n
            else None
        ),
    }


def _contrast(first, second):
    """Use A minus B for treatment, earlier minus later for same-arm drift."""
    order = first["arm"] + second["arm"]
    left, right = (second, first) if order == "BA" else (first, second)
    rates = [Fraction(str(w["rate"])) for w in (left, right)]
    ratio = min(rates) / max(rates)
    valid = left["valid"] and right["valid"]
    result = {
        "order": order,
        "stages": [left["stage"], right["stage"]],
        "rate_ratio": float(ratio),
        "valid": valid,
    }
    for stat in ("median_ns", "p95_ns"):
        a, b = left[stat], right[stat]
        result[stat] = {k: a[k] - b[k] for k in METRICS} if a and b else None
    if left["arm"] != right["arm"]:
        valid = valid and ratio >= MIN_RATE_RATIO
        delta = result["median_ns"]
        gain = valid and delta["cart"] >= THRESHOLD_NS
        result.update(
            valid=valid,
            cart_gain=gain,
            cart_reverse=valid and delta["cart"] <= -THRESHOLD_NS,
            hidden=gain and all(delta[k] < THRESHOLD_NS for k in OUTER),
        )
    return result


def score(windows):
    """Return descriptive contrasts and eligibility for the next experiment.

    The caller verifies identities, timing, coverage, and collection integrity.
    A partial sample remains visible but cannot qualify the experiment.
    """
    if type(windows) is not list or len(windows) != len(ORDER):
        raise ValueError("expected eight windows")
    stats = [_window(w, i) for i, w in enumerate(windows, 1)]
    pairs = [_contrast(stats[i], stats[i + 1]) for i in range(0, len(stats), 2)]
    eligible = all(p["valid"] for p in pairs)
    gains = sum(p["cart_gain"] for p in pairs)
    reversals = sum(p["cart_reverse"] for p in pairs)
    hidden = sum(p["hidden"] for p in pairs)
    return {
        "windows": stats,
        "pairs": pairs,
        "drift": [_contrast(stats[i], stats[i + 1]) for i in (1, 5)],
        "threshold_ns": THRESHOLD_NS,
        "min_rate_ratio": float(MIN_RATE_RATIO),
        "eligible": eligible,
        "gains": gains,
        "reversals": reversals,
        "hidden": hidden,
        "advance": eligible and gains >= 3 and reversals == 0 and hidden >= 2,
        "limitations": [
            "客户端调用耗时包含通信与等待，不能据此核定单笔 CPU 等待或排除传输重试。",
            "整程扣除推荐仅是耗时差，不代表移除推荐后的实际用时。",
            "四对窗口来自同一次实验，达到门槛仅支持继续检验 Agent 补查。",
            "整程未改善时不能据此认定用户受益。",
        ],
    }
