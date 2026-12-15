"""Compare the two pilot clock labels using only a synthetic frontend and clock.

Container and application clocks agree here. The comparison to a trailing
interval uses the known fixture, never an inference about log retention.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from triage import remediate
from triage.kube import KubeResult

_START = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _at(seconds):
    return (_START + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _checkout(index, completed, ms):
    return json.dumps(
        {
            "message": "request complete",
            "severity": "debug",
            "http.req.id": f"synthetic-order-{index}",
            "session": f"synthetic-session-{index}",
            "http.req.method": "POST",
            "http.req.path": "/cart/checkout",
            "http.resp.status": 200,
            "http.resp.took_ms": ms,
            "timestamp": _at(completed),
        }
    )


def _measure(*, delayed):
    # In both cases the second order arrives seven seconds before the
    # final read ends. Earlier polls see just the first order.
    events = [(5, 450), (240 if delayed else 72, 1)]
    offset = 150 if delayed else 30
    now = offset
    waited = 0
    polls = []

    def sleep(seconds):
        nonlocal now, waited
        if seconds != 15:
            raise ValueError("unexpected polling interval")
        now += seconds
        waited += seconds

    def read(args, timeout):
        nonlocal now
        if f"--since-time={_at(0)}" not in args or "--tail=-1" not in args:
            raise ValueError("unexpected monitor query")
        now += 1
        visible = [_checkout(i, at, ms) for i, (at, ms) in enumerate(events) if at <= now]
        polls.append(len(visible))
        return KubeResult(True, "\n".join(visible))

    clock = SimpleNamespace(time=lambda: _START.timestamp() + now, strptime=time.strptime)
    window = (
        {"min_seconds": 15, "max_seconds": 90, "span_from_since": True}
        if delayed
        else {"min_seconds": 45, "max_seconds": 120}
    )
    with patch.object(remediate, "time", clock):
        stats = remediate.observe(SimpleNamespace(_run=read), _at(0), sleep=sleep, **window)

    seconds = stats["seconds"]
    if (
        not remediate.reliable_observation(stats)
        or stats["since"] != _at(0)
        or type(seconds) is not (int if delayed else float)
        or seconds != (247 if delayed else 45)
        or polls != [1] * (6 if delayed else 3) + [2]
        or waited != (90 if delayed else 45)
        or now != (247 if delayed else 79)
        or (stats["requests"], stats["checkout_attempts"], stats["slow_180ms"]) != (2, 2, 1)
    ):
        raise ValueError("unexpected monitor timing or counts")
    trailing = [ms for at, ms in events if now - seconds <= at <= now]
    return stats, {
        "lookback_seconds" if delayed else "confirmation_seconds": offset,
        "wait_seconds": waited,
        "read_seconds": now - offset - waited,
        "since_to_read_end_seconds": now,
        "poll_requests": polls,
        "seconds": seconds,
        "counted": {"requests": stats["requests"], "slow_180ms": stats["slow_180ms"]},
        "trailing": {"requests": len(trailing), "slow_180ms": sum(ms >= 180 for ms in trailing)},
    }


def _case(*, delayed):
    stats, result = _measure(delayed=delayed)
    basis = "since" if delayed else "poll_wait"
    if stats.get("summary_revision") != "http-v4" or stats.get("seconds_basis") != basis:
        raise ValueError("unexpected clock basis")
    old = {**stats, "summary_revision": "http-v3"}
    del old["seconds_basis"]
    old_text = remediate.describe(old, checkout=True)
    new_text = remediate.describe(stats, checkout=True)
    old_label = f"最近 {stats['seconds']:.0f} 秒"
    new_label = "从查询起点至读取结束约 247 秒" if delayed else "轮询累计等待 45 秒"
    if (
        not old_text.startswith(old_label)
        or new_text != new_label + "，" + old_text[len(old_label) :]
        or (result["counted"] == result["trailing"]) != delayed
    ):
        raise ValueError("unexpected wording or trailing interval comparison")
    return {**result, "seconds_basis": basis, "old_label": old_label, "new_label": new_label}


def reproduce():
    """Return only relative durations, counts and fixed wording fragments."""
    return {"synthetic": True, "regular": _case(delayed=False), "delayed": _case(delayed=True)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, help="Create a new JSON file instead of writing to stdout")
    args = parser.parse_args(argv)
    try:
        text = json.dumps(reproduce(), ensure_ascii=False, indent=2, allow_nan=False)
        if args.out:
            with args.out.open("x", encoding="utf-8", newline="\n") as dest:
                dest.write(text + "\n")
        else:
            print(text)
    except (OSError, ValueError) as exc:
        parser.exit(2, f"Clock reproduction incomplete ({type(exc).__name__}).\n")


if __name__ == "__main__":
    main()
