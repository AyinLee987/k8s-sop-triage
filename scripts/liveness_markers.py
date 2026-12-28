"""Paired comparison of cross-read process markers on a single three-page sequence."""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from dataclasses import dataclass, replace
from pathlib import Path

from scripts import liveness_projection as projection
from scripts.liveness_windows import Frame, reconcile, validate, window

PAPER = projection.PAPER.with_name("LIVENESS_MARKERS.csv")
EXTRA = ("aux", "aux_status", "issues", "original")
FIELDS = (*projection.FIELDS, *EXTRA)


@dataclass(frozen=True)
class Page:
    cart: Frame
    redis: Frame
    wall_ms: int
    ordinary: str
    aux: str | None
    aux_status: str
    issues: tuple[str, ...]


@dataclass(frozen=True)
class Result:
    windows: tuple[tuple[int, int, float], ...]
    stopped: int | None
    reason: str
    comparable: bool


def run(pages, arm, route):
    """No rejoining after loss of a read. All policies keep the same within-read tests."""
    if arm not in ("A", "B", "C") or route not in projection.ARMS or len(pages) != 3:
        raise ValueError("expected three paired observations and one known policy")
    intervals = []
    first = None
    previous = None
    for number, p in enumerate(pages, 1):
        try:
            frame = getattr(p, route)
            if (
                not p.ordinary
                or p.cart.epoch != p.ordinary
                or p.redis.epoch != p.ordinary
            ):
                raise ValueError("missing ordinary process marker")
            if (
                p.cart.clock != p.redis.clock
                or p.cart.uid == p.redis.uid
                or p.cart.cid == p.redis.cid
            ):
                raise ValueError("unpaired read")
            if not isinstance(p.wall_ms, int) or p.wall_ms < 0:
                raise ValueError("invalid wall clock")
            common = [issue for issue in p.issues if issue != "since.started"]
            if common:
                raise ValueError("guard:" + "|".join(common))
            if arm == "A":
                if "since.started" in p.issues or p.ordinary != pages[0].ordinary:
                    raise ValueError("ordinary marker changed")
                chosen = p.ordinary
            elif arm == "B":
                if not p.aux or p.aux_status != "ok":
                    raise ValueError("probe marker " + p.aux_status)
                if p.aux != pages[0].aux:
                    raise ValueError("probe marker changed")
                chosen = p.aux
            else:
                chosen = "unchecked"
            f = replace(frame, epoch=chosen)
            validate(f)
            reconcile(f.count, f.le, f.inf, f.total, f.success + (f.unknown or 0))
            if first is None:
                first = f
            if f.identity != first.identity:
                raise ValueError("identity changed")
            if previous is not None:
                gap = p.wall_ms - pages[number - 2].wall_ms
                if gap <= 0 or abs(gap - (f.at - previous.at)) > 1000:
                    raise ValueError("clock discontinuity")
                intervals.append(window(previous, f))
            previous = f
        except ValueError as exc:
            return Result(tuple(intervals), number, str(exc), False)
    return Result(tuple(intervals), None, "", intervals[0][1] == 0)


def convert(folder):
    for row in projection.convert(folder):
        meta = json.loads(
            (folder / f"snapshot-{row['sample']}.json").read_text(encoding="utf8")
        )
        yield {
            **row,
            "aux": meta["aux"] or "",
            "aux_status": meta["aux_status"],
            "issues": "|".join(meta["issues"]),
            "original": str(meta["original"]),
        }


def decode(rows):
    if len(rows) != 6:
        raise ValueError("incomplete capture")
    pages = []
    end = -1
    for n in range(3):
        left, right = rows[2 * n : 2 * n + 2]
        frames = []
        for arm, row in zip(projection.ARMS, (left, right), strict=True):
            if (
                set(row) != set(FIELDS)
                or row["route"] != arm
                or row["sample"] != str(n + 1)
            ):
                raise ValueError("unexpected sample")
            if any(
                row[k] != left[k]
                for k in (*projection.TIMING, *EXTRA, "wall_ms", "node", "epoch")
            ):
                raise ValueError("mismatched pages")
            frames.append(projection.projected({k: row[k] for k in projection.FIELDS}))
        times = [int(left[k]) for k in projection.TIMING]
        if times[0] <= end or times != sorted(times) or times[1] >= times[2]:
            raise ValueError("invalid read sequence")
        end = times[-1]
        issues = tuple(filter(None, left["issues"].split("|")))
        if left["original"] != str(not issues) or ("since.started" in issues) != (
            left["epoch"] != rows[0]["epoch"]
        ):
            raise ValueError("inconsistent original decision")
        if left["aux_status"] == "ok":
            if not re.fullmatch(r"[0-9a-f]{24}", left["aux"]):
                raise ValueError("unbound auxiliary")
        elif (
            left["aux_status"] not in ("absent", "duplicate", "invalid") or left["aux"]
        ):
            raise ValueError("ambiguous auxiliary")
        pages.append(
            Page(
                *frames,
                int(left["wall_ms"]),
                left["epoch"],
                left["aux"] or None,
                left["aux_status"],
                issues,
            )
        )
    return pages


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--input", type=Path)
    cli.add_argument("--csv", action="store_true")
    args = cli.parse_args()
    if args.input:
        rows = list(convert(args.input))
    else:
        with PAPER.open(encoding="utf8", newline="") as f:
            rows = list(csv.DictReader(f))
    pages = decode(rows)
    if args.csv:
        writer = csv.DictWriter(sys.stdout, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
        return
    for arm in ("A", "B", "C"):
        for route in projection.ARMS:
            print(arm, route, run(pages, arm, route))


if __name__ == "__main__":
    main()
