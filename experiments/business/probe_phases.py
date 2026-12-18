"""Compare two gRPC deadlines in virtual time using only an in-memory transport."""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

from triage.holmes_io import _same_json

from . import checkout_context as context

_MS = 1_000_000
_BUDGET = 1000
_SETTINGS = {
    "control": (0, 0, 0, False),
    "before_transport": (1200, 0, 0, False),
    "accepted_not_dispatched": (0, 1200, 0, False),
    "health_only": (0, 0, 1200, False),
    "dispatch_650": (0, 650, 0, False),
    "health_650": (0, 0, 650, False),
    "shared_650": (0, 650, 650, False),
    "fresh_650": (0, 650, 650, True),
    "shared_400": (0, 400, 400, False),
}


def _expected(before, dispatch, check, fresh):
    dial = min(_BUDGET, before + dispatch)
    budget = dial + _BUDGET if fresh else _BUDGET
    total = min(budget, dial + check)
    return {
        "connected": int(before < _BUDGET),
        "accepted": int(before < _BUDGET),
        "checked": int(dial < _BUDGET),
        "phase": "dial" if dial == _BUDGET else "health" if total == budget else "ready",
        "dial_ns": dial * _MS,
        "total_ns": total * _MS,
    }


def summarize(rows):
    if type(rows) is not list or len(rows) != len(_SETTINGS):
        raise ValueError("incomplete phase controls")
    data = {}
    for (key, delays), row in zip(_SETTINGS.items(), rows, strict=True):
        if not _same_json(_expected(*delays), row):
            raise ValueError("phase timing or observation mismatch")
        data[key] = {
            "phase": row["phase"],
            "accepted": row["accepted"],
            "connected": row["connected"],
            "checked": row["checked"],
            "dial_ms": row["dial_ns"] // _MS,
            "after_dial_ms": (row["total_ns"] - row["dial_ns"]) // _MS,
            "elapsed_ms": row["total_ns"] // _MS,
            "new_health_budget": delays[3],
        }
    return {
        "grpc_go": "1.71.0",
        "virtual_clock": True,
        "in_memory": True,
        "timeout_ms": _BUDGET,
        "cases": data,
    }


def run(source):
    return summarize(context._run(source, False, "TestCheckoutProbePhases"))


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--source", type=Path, required=True)
    args = cli.parse_args(argv)
    try:
        result = run(args.source)
    except (ValueError, RuntimeError, OSError, subprocess.TimeoutExpired):
        cli.exit(2, "Could not verify local gRPC phase controls.\n")
    print(json.dumps(result, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
