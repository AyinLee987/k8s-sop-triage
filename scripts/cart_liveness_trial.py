"""Replay synthetic basket reads and direct health checks on the same test pod."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from statistics import median

from scripts import cart_liveness_calls as calls
from scripts import cart_liveness_probes as probes
from scripts.liveness_windows import Frame

PAPER = Path(__file__).resolve().parents[1] / "docs" / "CART_LIVENESS.json"
SCHEDULE = (9, 39, 59, 89, 109, 139)
SAMPLE_KEYS = {
    "index",
    "before",
    "after",
    "at",
    "end",
    "wall_ms",
    "ordinary_ok",
    "ordinary",
    "epoch",
    "node",
    "uid",
    "ids",
    "counts",
}
METRICS = {"failed", "unknown", "le", "inf", "total", "count", "success"}


def read(folder):
    def one(name):
        return json.loads((folder / name).read_text(encoding="utf8"))

    return {
        "calls": one("calls.json"),
        "samples": [one(f"sample-{i:03}.json") for i in SCHEDULE],
    }


def export(data):
    """One anonymous JSON object per read or scrape. No resource names or payloads."""
    evaluate(data)
    return (
        "{\n"
        + ",\n".join(
            f'  "{k}": [\n'
            + ",\n".join(
                "    "
                + json.dumps(r, sort_keys=True, allow_nan=False, separators=(",", ":"))
                for r in data[k]
            )
            + "\n  ]"
            for k in ("calls", "samples")
        )
        + "\n}"
    )


def frames(samples):
    if len(samples) != 6:
        raise ValueError("expected six shared boundaries")
    series = {"cart": [], "redis": []}
    checks = []
    last = None
    for i, s in zip(SCHEDULE, samples, strict=True):
        if (
            set(s) != SAMPLE_KEYS
            or set(s["counts"]) != set(series)
            or set(s["ids"]) != {"server", "redis", "reader"}
        ):
            raise ValueError("unexpected capture fields")
        tokens = (s["ordinary"], s["epoch"], s["node"], s["uid"], *s["ids"].values())
        if (
            not all(re.fullmatch("[a-f0-9]{24}", t) for t in tokens)
            or len(set(s["ids"].values())) != 3
        ):
            raise ValueError("unbound identity")
        if (
            any(
                type(s[k]) is not int
                for k in ["index", "before", "after", "at", "end", "wall_ms"]
            )
            or type(s["ordinary_ok"]) is not bool
        ):
            raise ValueError("invalid timing or outcome")
        if s["index"] != i or s["end"] <= s["at"]:
            raise ValueError("unexpected boundary")
        if not s["ordinary_ok"]:
            checks.append(f"ordinary_within_{i}")
        if not i <= s["before"] <= s["after"] <= i + 2:
            checks.append(f"phase_{i}")
        if last:
            if last["ids"] != s["ids"] or last["end"] >= s["at"]:
                raise ValueError("container changed or overlapping sample")
            gap = s["at"] - last["at"]
            if abs((s["wall_ms"] - last["wall_ms"]) - gap) > 1000:
                checks.append(f"clock_{i}")
            if i % 50 == 39 and not 50000 <= gap <= 70000:
                checks.append(f"duration_{i}")
        for route, key in probes.CONTAINERS.items():
            stats = s["counts"][route]
            if set(stats) != METRICS:
                raise ValueError("unexpected metrics")
            f = Frame(
                node=s["node"],
                epoch=s["epoch"],
                pod="trial",
                uid=s["uid"],
                container=key,
                cid=s["ids"][key],
                restarts=0,
                at=s["at"],
                **stats,
            )
            series[route].append(f)
        last = s
    return series, checks


def sensitivity(data):
    """Additional observation checks. Do not change the registered cohort or outcome."""
    out = []
    for phase in range(3):
        left, right = data["samples"][2 * phase : 2 * phase + 2]
        # Polls record the latest *completed* request. Exclude the
        # request that might have been in flight at the first poll.
        core = [row for row in data["calls"] if 10 <= row["i"] - phase * 50 < 40]
        contained = [
            row for row in core if left["after"] + 1 < row["i"] <= right["before"]
        ]
        simple = [
            row
            for row in contained
            if row["ok"]
            and row["empty"]
            and row["reads"] == row["replies"] == 1
            and row["links"] > 0
            and not row["extra"]
        ]
        out.append(
            {
                "complete_between_polls": len(contained),
                "single_pair": len(simple),
                "elapsed_ms": median(r["elapsed_ms"] for r in simple)
                if simple
                else None,
                "held_ms": median(r["wait_ms"] for r in simple) if simple else None,
            }
        )
    return out


def evaluate(data):
    if set(data) != {"calls", "samples"}:
        raise ValueError("unknown bundle")
    work = calls.assess(data["calls"])
    series, checks = frames(data["samples"])
    health = probes.assess(**series)
    return {
        "supported": bool(work["supported"] and health["supported"] and not checks),
        "issues": checks,
        "sensitivity": sensitivity(data),
        "calls": work,
        "probes": health,
    }


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--input", type=Path)
    cli.add_argument("--export", action="store_true")
    args = cli.parse_args()
    data = (
        read(args.input) if args.input else json.loads(PAPER.read_text(encoding="utf8"))
    )
    print(export(data) if args.export else json.dumps(evaluate(data), indent=2))


if __name__ == "__main__":
    main()
