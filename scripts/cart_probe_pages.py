"""R148 offline projections. Only the page values may be shown to a reader."""

from __future__ import annotations

import json

from scripts import cart_live_replay as pair
from scripts import cart_liveness_trial as trial
from scripts.liveness_windows import natural

# Values are the visible buckets. C hides Cart and R hides Redis.
VISIBLE = {"A": "", "B": "CR", "C": "R", "R": "C"}
SIZES = {"two_pods": 24, "same_pod": 30}


def _fields(obj, *keys):
    if type(obj) is not dict or obj.keys() != set(keys):
        raise ValueError("missing or unexpected projection fields")


def check(page: dict) -> None:
    """Check the disclosure schema without inferring an arm from its measurements."""
    _fields(page, "layout", "identity_ok", "window_ok", "business", "cart", "redis")
    layout = page["layout"]
    if (
        type(layout) is not str
        or layout not in SIZES
        or page["identity_ok"] is not True
        or page["window_ok"] is not True
    ):
        raise ValueError("unverified layout, identity or window")

    business = page["business"]
    _fields(business, "n", "slow")
    if (
        not natural(business["n"])
        or business["n"] != SIZES[layout]
        or not natural(business["slow"])
        or business["slow"] > business["n"]
    ):
        raise ValueError("invalid business counts")

    for side in ("cart", "redis"):
        probe = page[side]
        _fields(probe, "success", "failed", "unknown", "bucket", "slow")
        if (
            not all(natural(probe[k]) for k in ("success", "failed", "unknown"))
            or probe["success"] < 4
            or probe["failed"]
            or probe["unknown"]
            or type(probe["bucket"]) is not bool
        ):
            raise ValueError("invalid probe counts or availability")
        slow = probe["slow"]
        if probe["bucket"]:
            if not natural(slow) or slow > probe["success"]:
                raise ValueError("invalid observed bucket")
        elif slow is not None or layout == "same_pod":
            raise ValueError("unexpected masked bucket or disclosed count")


def _pair_page(row, visible):
    def probe(side):
        p = row[side]
        return {
            "success": p["success"],
            "failed": p["failed"],
            "unknown": p["unknown"],
            "bucket": side in visible,
            "slow": p["slow"] if side in visible else None,
        }

    return {
        "layout": "two_pods",
        "identity_ok": True,
        "window_ok": True,
        "business": {"n": row["attempts"], "slow": row["requests_slow"]},
        "cart": probe("C"),
        "redis": probe("R"),
    }


def _same_pod_page(data):
    result = trial.evaluate(data)
    if not result["supported"]:
        raise ValueError("unsupported same-Pod trial")
    calls = [call for call in data["calls"] if 60 <= call["i"] <= 89]
    probes = {
        p["route"]: {
            "success": p["successes"],
            "failed": p["failures"],
            "unknown": p["unknowns"],
            "bucket": True,
            "slow": p["above_100ms"],
        }
        for p in result["probes"]["windows"]
        if p["interval"] == 2
    }
    return {
        "layout": "same_pod",
        "identity_ok": True,
        "window_ok": True,
        "business": {
            "n": len(calls),
            "slow": sum(call["elapsed_ms"] > 100 for call in calls),
        },
        "cart": probes["cart"],
        "redis": probes["redis"],
    }


def pages() -> dict[tuple[int, str], dict]:
    """Release all 37 projections together after replaying both public exports."""
    rows = pair.replay(json.loads(pair.SOURCE.read_text(encoding="utf-8")))
    if len(rows) != 9 or not all(r["valid"] and r["match"] for r in rows):
        raise ValueError("all nine paired windows must be valid and match")
    result = {
        (row["stage"], arm): _pair_page(row, visible)
        for row in rows
        for arm, visible in VISIBLE.items()
    }
    result[0, "B"] = _same_pod_page(json.loads(trial.PAPER.read_text(encoding="utf-8")))
    for page in result.values():
        check(page)
    return result
