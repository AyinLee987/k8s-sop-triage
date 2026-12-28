"""Replay the nested trace feasibility trial using de-identified receipts only."""

from __future__ import annotations

import json
from pathlib import Path
from statistics import median

from experiments.business.recommendation_probe_worker import TIMES, linked, schedule

PAPER = Path(__file__).resolve().parents[1] / "docs" / "RECOMMENDATION_PROBE.json"
EXPECTED_IMAGE = "us-central1-docker.pkg.dev/google-samples/microservices-demo/recommendationservice@sha256:2f3eae327b743160033cec8662362e2190f9aa9a04a1ace1bd05f19106ed4bd3"
NS = 1_000_000


def read():
    return json.loads(PAPER.read_text(encoding="utf8"))


def band(delta):
    if delta < 0:
        return None
    if delta <= 30 * NS:
        return False
    if delta >= 60 * NS:
        return True
    return None


def elapsed(row):
    if not linked(row):
        return None
    server, client = sorted(row["spans"], key=lambda x: x["kind"])
    if not all(type(span["ok"]) is bool for span in (server, client)):
        return None
    if not (row["ok"] is True and row["catalog"][0]["sampled"] is True):
        return None
    return (
        row["elapsed"],
        server["end"] - server["start"],
        client["end"] - client["start"],
    )


def views(values):
    """Readings are all validated before masking. Compare timing, not provenance."""
    total, s, c = values
    return {
        "total": (band(total),),
        "server": (band(s), band(total - s)),
        "client": (band(c), band(total - c)),
        "nested": (band(c), band(s - c), band(total - s)),
    }


def measured(row):
    """Ground truth here is the actual monotonic duration of each artificial wait."""
    gate = row["gateway"][0]
    witness = (row["catalog"][0]["sleep"], gate["sleep"])
    if not (
        0 <= witness[0] <= gate["roundtrip"]
        and gate["roundtrip"] + witness[1] <= row["elapsed"]
    ):
        raise ValueError("incompatible monotonic witnesses")
    return tuple(map(band, witness))


def evaluate(batch):
    meta, rows = batch["result"], batch["data"]
    if (
        batch["image"] != EXPECTED_IMAGE
        or meta["result"] != "complete"
        or meta["rows"] != len(rows)
        or len(rows) != 25
    ):
        raise ValueError("incomplete trial")
    planned = [(0, 0), *schedule()]
    groups = {choice: [] for choice in TIMES}
    counts = {"total": 0, "server": 0, "client": 0, "nested": 0}
    refs = set()
    for i, (row, plan) in enumerate(zip(rows, planned, strict=True)):
        if row["i"] != i or (row["inside"], row["outside"]) != plan:
            raise ValueError("unexpected schedule")
        if any(not 1 <= s["batch"] <= meta["batches"] for s in row["spans"]):
            raise ValueError("unknown export batch")
        values = elapsed(row)
        if values is None:
            if not i:
                raise ValueError("missing preflight")
            continue
        identifiers = {row["parent"], *(s["id"] for s in row["spans"])}
        if identifiers & refs:
            raise ValueError("reused label in this capture")
        refs.update(identifiers)
        if not i:
            continue
        a, b = measured(row)
        if a is None or b is None or (a, b) != tuple(map(bool, plan)):
            raise ValueError("unconfirmed intervention")
        groups[plan].append(values)
        for kind, seen in views(values).items():
            # Long total alone cannot identify which site waited. A slow server
            # is a proxy only in this design with no extra local work.
            expected = (a, False, b) if kind == "nested" else (a, b)
            if kind == "total":
                counts[kind] += int(seen == (False,) and not a and not b)
            else:
                counts[kind] += int(seen == expected)
    return {
        "planned": 24,
        "business": sum(r["ok"] is True for r in rows[1:]),
        "linked": sum(map(len, groups.values())),
        "unrelated": meta["foreign"],
        "matches": counts,
        "medians_ms": {
            f"{a}+{b}": [
                round(median(series) / NS, 3) for series in zip(*group, strict=True)
            ]
            for (a, b), group in groups.items()
        },
    }


if __name__ == "__main__":
    print(json.dumps(evaluate(read()), indent=2))
