"""R184. Replay paired page responses without inferring content from HTTP status.

Every difference is target minus simultaneous control. A request is retained
even when it fails. Missing or failed samples suppress the aggregate gates.
Cluster identity and timing guards must be checked before export.
"""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path
from statistics import median

from scripts import harness_session as h

FILE = Path(__file__).resolve().parents[1] / "docs/ADS_PAIRED.json"
SIZES = {"healthy": 120, "early": 64, "late": 166}
ROUTES = ("home", "product")
MS = 1_000_000


def require(ok):
    if not ok:
        raise ValueError("invalid paired ad observations")


def validate(row):
    require(type(row) is list and len(row) == 7)
    late, elapsed, status, main, ad, took, warn = row
    require(
        all(type(x) is int and 0 <= x < 2**53 for x in (late, elapsed, status, took))
    )
    require(status == 0 or 100 <= status <= 599)
    require(all(type(x) is bool for x in (main, ad, warn)))


def p95(values):
    if not values:
        return None
    return sorted(values)[(95 * len(values) - 1) // 100]


def side(rows):
    http = sum(r[2] == 200 for r in rows)
    return {
        "http_200": http,
        "failed": len(rows) - http,
        "main": sum(r[3] for r in rows),
        "ads": sum(r[4] for r in rows),
        "warnings": sum(r[6] for r in rows),
        "ge110": sum(r[5] >= 110 for r in rows),
        "ge180": sum(r[5] >= 180 for r in rows),
        "frontend_p95_ms": p95([r[5] for r in rows]),
        "client_p95_ms": p95([r[1] / MS for r in rows]),
        "max_late_ns": max((r[0] for r in rows), default=None),
    }


def route(pairs, target):
    """Describe one route. Every underlying pair remains in the denominator."""
    require(type(pairs) is list and target in ("A", "B"))
    for pair in pairs:
        require(type(pair) is list and len(pair) == 2)
        for row in pair:
            validate(row)
    i = 0 if target == "A" else 1
    left, right = [pair[i] for pair in pairs], [pair[1 - i] for pair in pairs]
    return {
        "pairs": len(pairs),
        "complete": sum(all(r[2] == 200 and r[3] for r in pair) for pair in pairs),
        "target": side(left),
        "control": side(right),
        "frontend_paired_ms": median(
            a[5] - b[5] for a, b in zip(left, right, strict=True)
        )
        if pairs
        else None,
        "client_paired_ms": median(
            a[1] - b[1] for a, b in zip(left, right, strict=True)
        )
        / MS
        if pairs
        else None,
    }


def summary(pairs, target):
    """A continuous prefix starting at pair one. Odd requests are home pages."""
    require(type(pairs) is list)
    return {name: route(pairs[index::2], target) for index, name in enumerate(ROUTES)}


def gap(row, field):
    return Fraction(row["target"][field] - row["control"][field], row["pairs"])


def contrast(before, after):
    if not before["pairs"] or not after["pairs"]:
        return None
    # Use exact count fractions up to and including threshold tests.
    slow = 100 * (gap(after, "ge180") - gap(before, "ge180"))
    ad_loss = -100 * gap(after, "ads")
    shift = after["frontend_paired_ms"] - before["frontend_paired_ms"]
    return {
        "frontend_shift_ms": shift,
        "client_shift_ms": after["client_paired_ms"] - before["client_paired_ms"],
        "ge110_shift_pp": float(100 * (gap(after, "ge110") - gap(before, "ge110"))),
        "ge180_shift_pp": float(slow),
        "ad_loss_pp": float(ad_loss),
    }


def inspect_round(data, target):
    require(type(data) is dict and data.keys() == {"target", *SIZES})
    require(data["target"] == target)
    windows = {key: summary(data[key], target) for key in SIZES}
    valid = True
    for key, n in SIZES.items():
        for name, row in windows[key].items():
            if (
                row["complete"] != row["pairs"]
                or row["pairs"] != n // 2
                or row["complete"] < 32
            ):
                valid = False
            if name == "product":
                if row["control"]["ads"] != row["pairs"]:
                    valid = False
                if key == "healthy" and row["target"]["ads"] != row["pairs"]:
                    valid = False
    effects = {
        phase: {
            name: contrast(windows["healthy"][name], windows[phase][name])
            for name in ROUTES
        }
        for phase in ("early", "late")
    }
    return {"target": target, "valid": valid, **windows, "effects": effects}


def gates(rounds):
    result = {}
    for name in ROUTES:
        # Gate on the late window only. No pooling across routes or directions.
        result[name] = {
            "median_ge25": all(
                r["effects"]["late"][name]["frontend_shift_ms"] >= 25 for r in rounds
            ),
            "slow_ge4pp": all(
                100 * (gap(r["late"][name], "ge180") - gap(r["healthy"][name], "ge180"))
                >= 4
                for r in rounds
            ),
        }
    result["product"]["ad_loss_ge90pp"] = all(
        -100 * gap(r["late"]["product"], "ads") >= 90 for r in rounds
    )
    return result


def summarize(data):
    require(type(data) is list and len(data) == 2)
    rounds = [
        inspect_round(row, target) for target, row in zip(("A", "B"), data, strict=True)
    ]
    valid = all(row["valid"] for row in rounds)
    return {"valid": valid, "rounds": rounds, "gates": gates(rounds) if valid else None}


SPAN = 1050
SECOND = 1_000_000_000


def first_odd(ack_ns, absent_seq, marker, seconds):
    """Select a home page after both the clock and observed-sequence margins."""
    start = max(
        marker + 4,
        absent_seq + seconds + 5,
        (ack_ns + SECOND - 1) // SECOND + seconds + 4,
    )
    return start + (start % 2 == 0)


def validate_series(pairs, size):
    require(type(pairs) is list and len(pairs) == size)
    for pair in pairs:
        require(type(pair) is list and len(pair) == 2)
        for row in pair:
            validate(row)
            require(0 < row[1] and row[0] < SECOND)
            require(row[2] == 200 and row[3])


def recovered(pairs):
    """Verify both routes, including the absence of ads on the home page."""
    validate_series(pairs, 8)
    return all(
        row[4] == (seq % 2 == 0) and not row[6]
        for seq, pair in enumerate(pairs, 1)
        for row in pair
    )


def replay_round(record, target):
    """Verify run-relative markers before selecting the three fixed windows.

    The command markers are the largest completed ordinals seen immediately
    before and after a scale request. They do not timestamp the actual loss.
    """
    require(
        type(record) is dict
        and record.keys() == {"target", "pairs", "clock", "recovery"}
    )
    require(record["target"] == target)
    pairs, clock = record["pairs"], record["clock"]
    validate_series(pairs, SPAN)
    require(
        type(clock) is dict
        and clock.keys()
        == {
            "before",
            "after",
            "issued_ns",
            "returned_ns",
            "absent_ns",
            "absent_seq",
            "marker120",
            "marker600",
            "first120",
            "first600",
        }
    )
    require(all(type(v) is int and 0 < v < 2**53 for v in clock.values()))
    require(clock["issued_ns"] <= clock["returned_ns"] <= clock["absent_ns"])
    require(
        SIZES["healthy"]
        <= clock["before"]
        <= clock["after"]
        <= clock["absent_seq"]
        < clock["marker120"]
        < clock["marker600"]
        <= SPAN
    )
    starts = {"healthy": 1}
    for key, seconds in (("early", 120), ("late", 600)):
        q = first_odd(
            clock["absent_ns"], clock["absent_seq"], clock[f"marker{seconds}"], seconds
        )
        require(q == clock[f"first{seconds}"] and q % 2 == 1)
        starts[key] = q
    require(
        starts["early"] + SIZES["early"] <= starts["late"]
        and starts["late"] + SIZES["late"] - 1 <= SPAN
    )
    require(type(record["recovery"]) is list and 1 <= len(record["recovery"]) <= 10)
    checks = [recovered(trial) for trial in record["recovery"]]
    require(checks[-1] and not any(checks[:-1]))
    sample = {
        "target": target,
        **{k: pairs[q - 1 : q - 1 + SIZES[k]] for k, q in starts.items()},
    }
    # First 25 pairs after the pre-command read are observational only.
    # Select by absolute ordinal to avoid switching routes when 'before' is odd.
    transition = pairs[clock["before"] : clock["before"] + 25]
    notes = {
        "starts": starts,
        "switch_first": clock["before"] + 1,
        "switch": {
            name: route(transition[(index - clock["before"]) % 2 :: 2], target)
            for index, name in enumerate(ROUTES)
        },
        "recovery_attempts": len(checks),
        "max_pair_start_gap_ns": max(abs(a[0] - b[0]) for a, b in pairs),
        "max_late_ns": max(r[0] for p in pairs for r in p),
    }
    return sample, notes


def replay(data):
    require(type(data) is list and len(data) == 2)
    runs = [replay_round(r, s) for r, s in zip(data, ("A", "B"), strict=True)]
    return {
        **summarize([sample for sample, _ in runs]),
        "schedule": [details for _, details in runs],
    }


if __name__ == "__main__":
    print(h.encode(replay(h.get(FILE))))
