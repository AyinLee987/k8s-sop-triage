"""Measure one add-to-cart failure boundary per isolated, in-memory Online Boutique request."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from . import catalog_path, upstream

NOTE = "临时上游前端和进程内 gRPC 替身。地址数来自测试解析器配置，没有查询 Kubernetes。写入数量来自本次请求的独立模拟状态。"
TEST = "TestCartBoundary"
PREFIX = "CART_BOUNDARY="
FIELDS = ("case", "http", "catalog", "cart", "addresses", "dialed", "admitted", "handled", "units")
STAGES = (
    "catalog_error",
    "empty_resolver",
    "dial_failed",
    "intercepted",
    "before_write",
    "after_write",
    "success",
)


def capture(source):
    if not isinstance(source, Path):
        raise TypeError("a local pinned checkout is required")
    with catalog_path._run_fixture(source, TEST) as (_, proc):
        return catalog_path._read_result(proc, TEST, PREFIX)


def _check(row):
    """Treat the control label as an assertion to test against the observations."""
    if not isinstance(row, dict) or set(row) != set(FIELDS) or row["case"] not in STAGES:
        raise ValueError("invalid boundary record")
    stage = row["case"]
    pos = STAGES.index(stage)
    expected = (
        stage,
        302 if stage == "success" else 500,
        "Unavailable" if stage == "catalog_error" else "OK",
        "none" if stage == "catalog_error" else "OK" if stage == "success" else "Unavailable",
        0 if stage == "empty_resolver" else 1,
        pos >= 2,
        pos >= 3,
        pos >= 4,
        2 if pos >= 5 else 0,
    )
    if any(
        type(row[key]) is not type(value) or row[key] != value
        for key, value in zip(FIELDS, expected, strict=True)
    ):
        raise ValueError("control and observed stages disagree")


def verified(rows):
    if not isinstance(rows, list) or len(rows) != len(STAGES):
        raise ValueError("incomplete boundary controls")
    for row in rows:
        _check(row)
    by_case = {r["case"]: r for r in rows}
    if tuple(sorted(by_case)) != tuple(sorted(STAGES)):
        raise ValueError("duplicate boundary control")
    return [{k: by_case[stage][k] for k in FIELDS} for stage in STAGES]


def indistinguishable(rows):
    """Which of the failed requests still have the same evidence as another control?"""
    fields = []
    result = []
    for category, extra in (
        ("http", ("http",)),
        ("caller", ("catalog", "cart")),
        ("resolver", ("addresses",)),
        ("dial", ("dialed",)),
        ("server", ("admitted",)),
        ("handler", ("handled",)),
        ("write", ("units",)),
    ):
        fields.extend(extra)
        groups = {}
        for row in rows:
            if row["http"] != 500:
                continue
            groups.setdefault(tuple(row[k] for k in fields), []).append(row["case"])
        pairs = sum(len(g) * (len(g) - 1) // 2 for g in groups.values())
        result.append(
            {
                "added": category,
                "groups": len(groups),
                "tied_pairs": pairs,
                "unresolved": [v for v in groups.values() if len(v) > 1],
            }
        )
    return result


def run(source, repeats=1):
    if type(repeats) is not int or not 1 <= repeats <= 20:
        raise ValueError("expected one through twenty independent runs")
    rows = verified(capture(source))
    for _ in range(repeats - 1):
        if verified(capture(source)) != rows:
            raise ValueError("inconsistent repeated observations")
    return {
        "version": 1,
        "revision": upstream.REVISION,
        "repeats": repeats,
        "note": NOTE,
        "cases": rows,
        "cumulative": indistinguishable(rows),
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
        with args.out.open("x", encoding="utf8", newline="\n") as dest:
            dest.write(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
    except Exception:  # noqa: BLE001 - no build logs or request material in the public report
        parser.exit(2, "Cannot verify pinned frontend, local gRPC controls or output.\n")
    print(json.dumps({"runs": args.repeats, "controls": len(result["cases"])}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
