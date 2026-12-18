"""Move one identical wait across an unmodified offline checkout's nine RPC positions."""

from __future__ import annotations

import argparse
import json
import subprocess
from collections import Counter, defaultdict
from pathlib import Path

from experiments.business import checkout_context as context

_MS = 1_000_000
_WAITS = (183, 868)
_STEPS = (
    "GetCart",
    "GetProduct",
    "Convert(item)",
    "GetQuote",
    "Convert(shipping)",
    "Charge",
    "ShipOrder",
    "EmptyCart",
    "SendOrderConfirmation",
)
_NAMES = tuple(dict.fromkeys(context._METHODS))


def _panel(row):
    """Inputs are measurements only. No intended delay, target or method argument."""
    if type(row) is not dict or row.keys() != {
        "paid_ns",
        "tail_ns",
        "charge_start_ns",
        "client_ns",
        "server_ns",
    }:
        raise ValueError("invalid checkout result")
    logs = row["paid_ns"], row["tail_ns"]
    client, server = row["client_ns"], row["server_ns"]
    if not all(type(values) is list and len(values) == len(_STEPS) for values in (client, server)):
        raise ValueError("missing RPC durations")
    if not all(type(x) is int and 0 <= x <= 10**9 for x in (*logs, row["charge_start_ns"], *client, *server)):
        raise ValueError("invalid duration")
    if (
        client != server
        or sum(client[:6]) != logs[0]
        or sum(client[6:]) != logs[1]
        or sum(client[:5]) != row["charge_start_ns"]
    ):
        raise ValueError("inconsistent virtual clock")
    methods = Counter()
    for method, elapsed in zip(context._METHODS, client, strict=True):
        methods[method] += elapsed
    return {
        "log_intervals": logs,
        "charge_start": (*logs, row["charge_start_ns"]),
        "per_method": (*logs, *(methods[k] for k in _NAMES)),
        "per_call": (*logs, *client),
    }


def _distinguish(panels):
    result = {}
    for key in panels[0]:
        by_view = defaultdict(list)
        for step, panel in zip(_STEPS, panels, strict=True):
            by_view[panel[key]].append(step)
        result[key] = {
            "distinct": len(by_view),
            "isolated_steps": sum(len(names) == 1 for names in by_view.values()),
            "ambiguous": [names for names in by_view.values() if len(names) > 1],
        }
    return result


def summarize(rows):
    width = len(_STEPS) + 1
    if type(rows) is not list or len(rows) != len(_WAITS) * width:
        raise ValueError("missing or duplicated checkout trials")
    panels = [_panel(row) for row in rows]
    batches = []
    for i, ms in enumerate(_WAITS):
        control, *delayed = panels[i * width : (i + 1) * width]
        if any(control["per_call"]):
            raise ValueError("nonzero control")
        for j, panel in enumerate(delayed):
            expected = tuple(ms * _MS if pos == j else 0 for pos in range(len(_STEPS)))
            if panel["per_call"][2:] != expected:
                raise ValueError("unexpected delay position")
        batches.append(
            {
                "wait_ms": ms,
                "paid_ms": [p["log_intervals"][0] // _MS for p in delayed],
                "charge_start_ms": [p["charge_start"][2] // _MS for p in delayed],
                "tail_ms": [p["log_intervals"][1] // _MS for p in delayed],
                "views": _distinguish(delayed),
            }
        )
    return {
        "revision": context.upstream.REVISION,
        "virtual_clock": True,
        "in_memory_dependencies": True,
        "orders": len(rows),
        "controls": len(_WAITS),
        "checked_calls": len(rows) * len(_STEPS),
        "steps": list(_STEPS),
        "batches": batches,
    }


def run(source):
    return summarize(context._run(source, False, "TestCheckoutPaidWait"))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        report = run(args.source)
    except (ValueError, OSError, RuntimeError, subprocess.TimeoutExpired):
        parser.exit(2, "Could not verify the checkout marker controls.\n")
    print(json.dumps(report, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
