"""Recompute R147 from the public cart pair export, without cluster access.

The aliases and counters can verify continuity only at the published reads.
The operator checks the actual node, process, container, and Pod identities.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from experiments.business import cart_live_client as client
from experiments.business import catalog_live_client as schedule
from scripts import catalog_live_probe as probe
from scripts.catalog_live_replay import UNDECIDED, _business

SOURCE = Path(__file__).resolve().parents[1] / "docs" / "CART_LIVE_PAIR.json"
DELAYS = (None, "C", None, "R", None, "R", None, "C", None)
TARGETS = {"C": ("cart-live", "server"), "R": ("redis-live", "redis")}
FIELDS = {"stage", "delay", "completed", "before", "after", "payload", "queue"}
CLIENT_FIELDS = (
    "median_ms",
    "attempts",
    "ready_ms",
    "warmup_ms",
    "seed_ms",
    "missed",
    "failed",
    "late",
    "max_late_ms",
    "ready_events",
    "ready_losses",
    "redis_reads",
    "redis_ok",
)


def _page(page):
    if (
        type(page) is not dict
        or page.keys() != {"at", "took", "values"}
        or type(page["values"]) is not dict
        or page["values"].keys() != TARGETS.keys()
    ):
        raise ValueError("expected both liveness targets")
    at, took = page["at"], page["took"]
    if (
        any(type(n) not in (int, float) or not 0 <= n < 2**53 for n in (at, took))
        or not at < at + took
    ):
        raise ValueError("invalid scrape clock")
    for side, (pod, container) in TARGETS.items():
        value = page["values"][side]
        if type(value) is not dict:
            raise ValueError("missing reading")
        if value.keys() == {"invalid"} and type(value["invalid"]) is str:
            continue
        expected = {
            "namespace": "copy",
            "pod": pod,
            "container": container,
            "uid": side,
            "epoch": "1",
        }
        if "invalid" in value or not expected.items() <= value.items():
            raise ValueError("unexpected cart pair identity")
    return at + took


def _check(item, stage, delay):
    if (
        type(item) is not dict
        or item.keys() != FIELDS
        or type(item["stage"]) is not int
        or item["stage"] != stage
        or item["delay"] != delay
        or type(item["completed"]) is not bool
        or type(item["payload"]) is not list
    ):
        raise ValueError("unexpected trial schema or schedule")
    q = item["queue"]
    if delay is None:
        if q is not None:
            raise ValueError("unexpected baseline queue")
    elif (
        type(q) is not dict
        or not q.keys() <= {"packets", "drops"}
        or any(type(v) is not int or v < 0 for v in q.values())
    ):
        raise ValueError("invalid queue report")


def _span(payload):
    # A lower bound: setup is sequential. Redis INFO and scheduling overhead are unmeasured.
    rows = payload[-1]
    setup = (payload[1] or 0) + sum(ns for seq, ns, _, _ in rows if seq <= 0)
    elapsed = max(
        (seq - 1) * schedule.PERIOD_NS + late + ns
        for seq, ns, late, _ in rows
        if seq > 0
    )
    return (setup + elapsed) / 1e9


def replay(data: list[dict]) -> list[dict]:
    """Retain invalid windows. Distinguish them from valid but inconclusive slow ratios."""
    if type(data) is not list or len(data) != len(DELAYS):
        raise ValueError("expected all nine windows")
    results = []
    previous = last_reads = None
    previous_done = 0.0
    for stage, delay in enumerate(DELAYS, 1):
        item = data[stage - 1]
        _check(item, stage, delay)
        start, end = item["before"], item["after"]
        start_done, end_done = _page(start), _page(end)
        if (
            (stage == 1 and start["at"] != 0)
            or (stage > 1 and start["at"] < previous_done + 20)
            or end["at"] <= start_done
        ):
            raise ValueError("overlapping scrapes or missing settling time")
        payload = item["payload"]
        traffic = client.parse(json.dumps(payload, allow_nan=False))
        if traffic["stage"] != stage:
            raise ValueError("client stage mismatch")
        covered = item["completed"] and traffic["valid"]
        if covered and _span(payload) > end["at"] - start_done:
            raise ValueError("client measurements cannot fit between scrapes")

        reads = traffic["redis_before"]
        continuous = stage == 1 or (
            last_reads is not None
            and reads is not None
            and all(reads[k] >= last_reads[k] for k in client.COMMANDS)
        )
        probes = {
            s: probe.compare(
                start["values"][s],
                end["values"][s],
                previous=previous[s] if previous else None,
            )
            for s in TARGETS
        }
        valid = covered and continuous and all(p["valid"] for p in probes.values())
        business = _business(traffic["slow"]) if valid else UNDECIDED
        expected = "fast" if delay is None else "slow"
        result = {
            "stage": stage,
            "delay": delay,
            "valid": valid,
            "match": valid and business == expected,
            "business": business,
            "requests_slow": traffic["slow"],
            "completed": item["completed"],
            "client_valid": traffic["valid"],
            "redis_continuous": continuous,
            **{k: traffic[k] for k in CLIENT_FIELDS},
            "queue": item["queue"],
        }
        for side, p in probes.items():
            decision = p["decision"] if valid else UNDECIDED
            result["match"] &= decision == ("slow" if delay == side else "fast")
            result[side] = {
                "probe": decision,
                "n": p["count"],
                "slow": p["slow"],
                "success": p["success"],
                "failed": p["failed"],
                "unknown": p["unknown"],
                "probe_reason": p["reason"],
            }
        results.append(result)
        previous, previous_done, last_reads = (
            end["values"],
            end_done,
            traffic["redis_after"],
        )
    return results


def main() -> int:
    """Return 0 for nine matches, 1 for valid nonmatches, 2 for invalid evidence."""
    try:
        results = replay(json.loads(SOURCE.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError) as error:
        print(f"Invalid cart export: {error}", file=sys.stderr)
        return 2
    for i, result in enumerate(results):
        row = {k: v for k, v in result.items() if k not in ("C", "R", "queue")}
        for s in TARGETS:
            row.update({f"{s}_{k}": v for k, v in result[s].items()})
        row.update({k: (result["queue"] or {}).get(k) for k in ("packets", "drops")})
        if i == 0:
            print(*row, sep="\t")
        print(*row.values(), sep="\t")
    if not all(r["valid"] for r in results):
        return 2
    return 0 if all(r["match"] for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
