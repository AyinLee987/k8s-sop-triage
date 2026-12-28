"""Locked phase diagnostic for a completed crossover, preserving both time blocks."""

import csv
import json
import sys
from pathlib import Path
from statistics import median

from scripts.quota_cross import audit

SOURCE = Path(__file__).resolve().parents[1] / "docs" / "QUOTA_CROSS.json"


def halves(values, size, offset=0):
    left = values[offset : offset + size]
    right = values[offset + size : offset + 2 * size]
    if len(left) != len(right) or len(left) != size:
        raise ValueError("short window")
    return median(left) - median(right)


def lag(values, starts, step):
    # Exactly the same 13 left endpoints for all three lags.
    differences = [values[j] - values[j + step] for j in range(13)]
    offsets = [abs(starts[j + step] - starts[j] - 930000000 * step) for j in range(13)]
    return {
        f"d{step}_us": median(differences),
        f"abs{step}_us": median(map(abs, differences)),
        f"slip{step}_us": max(offsets) / 1000,
    }


def inspect(record, start):
    events = record["reader"][start : start + 24]
    if len(events) != 24:
        raise ValueError("24 complete bursts required")
    values = [median(e["elapsed_us"]) for e in events]
    starts = [e["mono"] for e in events]
    hit = [sum(t > 20000 for t in e["elapsed_us"]) for e in events]
    splits = [halves(values, 10, i) for i in range(5)]
    lags = {k: v for i in (9, 10, 11) for k, v in lag(values, starts, i).items()}
    return {
        "block": start + 1,
        "period": record["phase"] + 1,
        "pod": record["pod"],
        "arm": record["arm"],
        "median_us": median(values),
        "original_us": halves(values, 12),
        **{f"cut{j + 1}_us": d for j, d in enumerate(splits)},
        "over": sum(abs(d) >= 20000 for d in splits),
        "flips": int(min(splits) < 0 < max(splits)),
        **lags,
        "smaller": int(lags["abs10_us"] < min(lags["abs9_us"], lags["abs11_us"])),
        "late_us": max(max(e["late_us"]) for e in events),
        "over20_first": sum(hit[:12]),
        "over20_last": sum(hit[12:]),
        "over20_by_batch": " ".join(map(str, hit)),
    }


def check(rows, affected):
    selected = [r for r in rows if (r["period"], r["pod"]) in affected]
    stable = all(not r["over"] and not r["flips"] for r in selected)
    wins = sum(r["smaller"] for r in rows if r["arm"] != "service")
    common = []
    for phase in (1, 2, 3):
        raw = [r["original_us"] for r in rows if r["period"] == phase]
        if len(raw) != 3:
            raise ValueError("incomplete period")
        if min(raw) >= 20000 or max(raw) <= -20000:
            common.append(phase)
    return {
        "stable": stable,
        "lag10": wins,
        "common": common,
        "pass": stable and wins >= 4 and not common,
    }


def diagnose(records):
    original = audit(records)
    affected = {
        (c["phase"] + 1, c["pod"]) for c in original["cells"] if "drift" in c["issues"]
    }
    blocks = [[inspect(r, k) for r in records] for k in (6, 30)]
    checks = [check(block, affected) for block in blocks]
    return blocks[0] + blocks[1], checks


if __name__ == "__main__":
    rows, checks = diagnose(json.loads(SOURCE.read_text(encoding="utf8")))
    writer = csv.DictWriter(sys.stdout, fieldnames=list(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
