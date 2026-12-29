"""Read sealed FL04 client summaries. Publish latency readings without resource identifiers."""

from __future__ import annotations

import csv
import json
from pathlib import Path

from experiments.business import slow_control as experiment
from experiments.business import slow_probe
from scripts import harness_session as h
from triage.log_time import NS, timestamp_ns

require = experiment.require


def _ns(ms):
    value = round(ms * 1_000_000)
    require(value / 1_000_000 == ms)
    return value


def verify_client(stage, earlier):
    """Derive the summary again from individual readings. Never send raw UTC times to public output."""
    decoded = []
    for row in stage["rows"]:
        item = row.copy()
        for name in ("elapsed", "late"):
            item[name + "_ns"] = _ns(item.pop(name + "_ms"))
        decoded.append(json.dumps(item))
    rebuilt = slow_probe.parse("\n".join(decoded))
    require(all(stage[k] == v for k, v in rebuilt.items()))
    if stage["start_utc"]:
        require(timestamp_ns(stage["start_utc"]) > earlier)
        earlier = timestamp_ns(stage["end_utc"])
    require(type(stage["verified"]) is bool)
    bg = stage["background"]
    if bg is not None:
        length = timestamp_ns(stage["end_utc"]) - timestamp_ns(stage["start_utc"])
        require(
            set(bg) == {"count", "failed", "span_ns"}
            and all(type(v) is int for v in bg.values())
        )
        require(
            0 <= bg["failed"] <= bg["count"]
            and 0 < bg["span_ns"] < length < bg["span_ns"] + 10 * NS
        )
    return earlier


def checked_stages(folder: Path, cut):
    stages = []
    earlier = timestamp_ns(cut)
    for step, arm in enumerate(experiment.ORDER, 1):
        stage = h.get(folder / f"stage-{step}.json")
        require((stage["stage"], stage["arm"]) == (step, arm))
        original = h.get(folder / f"client-{step}.json")
        require(original == {**stage, "background": None, "verified": False})
        earlier = verify_client(stage, earlier)
        stages.append(stage)
    result = experiment.contrasts(stages)
    previous = h.get(folder / "differences.json")
    require(
        previous["eligible"] == result["eligible"]
        and previous["pass"] == result["pass"]
    )
    for new, old in zip(
        result["differences_ms"], previous["differences_ms"], strict=True
    ):
        require(new.keys() == old.keys())
        for k, value in new.items():
            require(
                value == old[k]
                or (
                    value is not None
                    and old[k] is not None
                    and abs(value - old[k]) < 1e-8
                )
            )
    return stages


def table(stages, out, details=False):
    writer = csv.writer(out, lineterminator="\n")
    fields = (
        "attempts",
        "missed",
        "failed",
        "late",
        "max_late_ms",
        "median_ms",
        "slow",
        "valid",
        "verified",
    )
    if details:
        writer.writerow(
            ["stage", "arm", "seq", "status", "error", "elapsed_ns", "late_ns"]
        )
    else:
        writer.writerow(
            [
                "stage",
                "arm",
                "limit_m",
                "delay_on",
                *fields,
                "background_n",
                "background_failed",
                "background_span_ns",
            ]
        )
    for stage in stages:
        arm = stage["arm"]
        key = [stage["stage"], arm]
        if details:
            for row in stage["rows"]:
                writer.writerow(
                    [
                        *key,
                        row["seq"],
                        row["status"],
                        row["error"],
                        _ns(row["elapsed_ms"]),
                        _ns(row["late_ms"]),
                    ]
                )
        else:
            cpu, delay = experiment.factors(arm)
            bg = stage["background"] or {}
            writer.writerow(
                [
                    *key,
                    int(cpu[:-1]),
                    int(delay),
                    *[stage[k] for k in fields],
                    bg.get("count"),
                    bg.get("failed"),
                    bg.get("span_ns"),
                ]
            )


def export(folder: Path, out, *, details=False):
    host = h.get(folder / "host.json")
    require(h.digest(h.get(folder / "corpus.json")) == host["fingerprint"])
    controls = h.get(folder / "controls.json")
    require(
        controls["observed"] == host["observed"] and controls["confirm"]["slow"] >= 15
    )
    stages = checked_stages(folder, host["cut"])
    table(stages, out, details)
