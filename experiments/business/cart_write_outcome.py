"""Check add-to-cart outcomes with the pinned .NET cart store and a private in-memory cache."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from triage.cart_write_review import review
from triage.holmes_io import _same_json, parse_object

from . import cart_ordering, upstream

PREFIX = b"CART_WRITE_OUTCOME="
FAIL = "FailedPrecondition"
SINGLE = ("read_failed", "before_set", "after_set", "success")
ORDERS = ((True, 0), (True, 1), (False, 0), (False, 1))


def _single(name):
    applied = int(name in ("after_set", "success"))
    return {
        "case": name,
        "status": "OK" if name == "success" else FAIL,
        "reads": 1,
        "writes": int(name != "read_failed"),
        "commits": applied,
        "initial": 2,
        "observed": 2 + 2 * applied,
        "cached": 2 + 2 * applied,
        "repeated": 4 + 2 * applied,
    }


def _overlap(first, target):
    return {
        "target_first": first,
        "target_status": FAIL,
        "peer_status": FAIL,
        "reads": 2,
        "writes": 2,
        "commits": 1,
        "initial": 2,
        "observed": 4,
        "cached": 4,
        "target_commits": target,
        "peer_commits": 1 - target,
    }


def _checked(rows, expected):
    if type(rows) is not list or len(rows) != len(expected):
        raise ValueError("missing cart observations")
    ordered = []
    for pattern in expected:
        matches = [r for r in rows if _same_json(r, pattern)]
        if len(matches) != 1:
            raise ValueError("unexpected or duplicate cart observation")
        ordered.append({k: matches[0][k] for k in pattern})
    return ordered


def validate(payload):
    """Allow one exact protocol line. Never emit build or exception details."""
    lines = payload.splitlines()
    if len(lines) != 1 or not lines[0].startswith(PREFIX):
        raise ValueError("missing cart write control")
    data = parse_object(lines[0][len(PREFIX) :])
    if set(data) != {"single", "overlap"}:
        raise ValueError("unexpected challenge output")
    return {
        "single": _checked(data["single"], [_single(c) for c in SINGLE]),
        "overlap": _checked(data["overlap"], [_overlap(*args) for args in ORDERS]),
    }


def capture(source):
    source = Path(source).resolve(strict=True)
    with TemporaryDirectory(prefix="boutique-write-") as folder:
        root = Path(folder).resolve() / "temp"
        upstream.copy_sources(root, source)
        shutil.copyfile(upstream.HERE / "overlay" / "CartWriteOutcome.cs", root / upstream.CART / "Program.cs")
        return validate(cart_ordering.run_checks(root))


def _readback(row, attempts):
    return {
        "complete": True,
        "attempts": attempts,
        "initial": row["initial"],
        "added": 2,
        "observed": row["observed"],
    }


def compare(data):
    """Compare observable projections first, then check the result against per-attempt evidence."""
    singles = []
    for row in data["single"]:
        params = _readback(row, 1)
        outcome = review(**params)
        if outcome["target_committed"] is not bool(row["commits"]):
            raise ValueError("unsupported single-attempt decision")
        singles.append({"case": row["case"], "readback_only": outcome})
    paired = []
    for first in (True, False):
        pair = [r for r in data["overlap"] if r["target_first"] is first]
        public = [{k: v for k, v in r.items() if k not in ("target_commits", "peer_commits")} for r in pair]
        if len(pair) != 2 or public[0] != public[1]:
            raise ValueError("unmatched overlap controls")
        params = _readback(public[0], 2)
        totals = review(**params, commits=public[0]["commits"])
        if totals["target_committed"] is not None or totals["next_check"] != "matched_commit":
            raise ValueError("aggregate observations did not preserve uncertainty")
        results = []
        for row in pair:
            attributed = review(
                **params, commits=row["commits"], matched=True, target_commits=row["target_commits"]
            )
            if attributed["target_committed"] is not bool(row["target_commits"]):
                raise ValueError("mismatched per-attempt decision")
            results.append(attributed)
        paired.append({"public": public[0], "aggregate_review": totals, "with_attempt_evidence": results})
    return {"isolated": singles, "paired": paired}


def run(source, repeats):
    if type(repeats) is not int or not 1 <= repeats <= 20:
        raise ValueError("invalid repeat count")
    data = capture(source)
    for _ in range(1, repeats):
        if not _same_json(data, capture(source)):
            raise ValueError("inconsistent .NET cart observations")
    return {
        "version": 1,
        "revision": upstream.REVISION,
        "repeats": repeats,
        "note": "上游 RedisCartStore 配合独立内存缓存。异常详细信息只在进程内比较。重复加购只在字节副本进行。并发实验所有写入基于相同快照，未连接 Redis。",
        "observations": data,
        "comparisons": compare(data),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=1)
    args = parser.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        parser.error("use a new filename")
    try:
        result = run(args.source, args.repeats)
        with args.out.open("x", encoding="utf8", newline="\n") as out:
            out.write(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2) + "\n")
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired, RecursionError):
        parser.exit(2, "Cannot verify local .NET cart evidence or publish the result.\n")
    print(
        json.dumps(
            {
                "runs": args.repeats,
                "isolated": len(result["observations"]["single"]),
                "matched_pairs": len(result["comparisons"]["paired"]),
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
