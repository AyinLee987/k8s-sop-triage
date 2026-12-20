"""Read-only comparison of the named counter preview. No replay of archived requests."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (0, 1)]

import restart_handoff as old

from triage import decision_columns, restart_names, tool_coach
from triage.redecision import require

WORLDS = {"late": (0, 3), "clear": (0, 0), "front": (2, 0)}


def named(scene):
    req = old.messages(scene)[0]["tool_calls"][0]
    params = restart_names.preview(req)
    a, b = WORLDS[scene]
    return params["columns"], [
        "NAME PHASE IMAGE READY STATUS_NAMES STATUS_RESTARTS",
        "cart-east Running cart:v8 true server 0",
        f"cart-west Running cart:v8 true,true log-shipper,server {a},{b}",
        "checkout Running checkout:v5 true server 0",
    ]


def verify(binary=None):
    stats = Counter()
    for scene, expected in WORLDS.items():
        page = named(scene)
        if binary:
            old.verify_tables(binary, scene, [old.tables(scene)[0], page])
            stats["kubectl"] += 2
        request, reply = old.receipts([page])
        counters = tuple(
            restart_names.count(request["tool_calls"][0], reply, pod="cart-west", container=c)
            for c in ("log-shipper", "server")
        )
        require(counters == expected)
        stats["named"] += 1
    return stats


def archive():
    import restart_scope_replay as audit

    from scripts import redecision

    stats = Counter()
    for _, history, calls in redecision.histories():
        stats["cases"] += 1
        positions = {t["issued"]: t for t in audit.tables(history, calls, Counter())}
        for pos, req, _ in tool_coach._arrivals(history, latest_only=False):
            if not (row := positions.get(pos["issued"])):
                continue
            stats[row["scope"]] += 1
            if patch := restart_names.preview(req):
                params = decision_columns.table_args(req)
                require(row["scope"] == "first" and patch == {**params, "columns": patch["columns"]})
                stats["candidates"] += 1
                stats["extra_argument_bytes"] += len(patch["columns"].encode()) - len(
                    params["columns"].encode()
                )
    return stats


if __name__ == "__main__":
    cli = argparse.ArgumentParser(allow_abbrev=False)
    cli.add_argument("--kubectl", type=Path)
    cli.add_argument("--archive", action="store_true")
    args = cli.parse_args()
    print(
        json.dumps(
            {"controls": verify(args.kubectl), "archive": archive() if args.archive else None}, sort_keys=True
        )
    )
