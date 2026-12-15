"""Replay pinned Holmes frontend queries against a synthetic final monitor sample.

One Pod, one container, retained logs, unique request completions. Known poll
identities are independent of the query. This does not model log rotation,
model-side truncation or how an agent would learn an absolute window.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import log_window_repro as pinned
from triage.log_preview import split_output

WIDTH = 180
POD = "frontend-synthetic"
# Host completion seconds, checkout. The final poll actually captured rows
# 1..9 (1..4 in the early-cut case). No membership flag goes to the log tool.
STREAM = (
    (-45, True),
    (2, True),
    (35, False),
    (60, True),
    (110, False),
    (171, True),
    (173, False),
    (174, False),
    (175, False),
    (180, False),
    (181, True),
    (189, False),
    (205, True),
)
ORDERS = {i for i, (_, order) in enumerate(STREAM) if order}


@dataclass(frozen=True)
class Case:
    delay_s: int = 30
    limit: int = 20
    app_ahead_s: int = 0
    container_ahead_s: int = 0
    cutoff_s: int = WIDTH

    def truth(self):
        # A fixture of the final poll, never reconstructed from query bounds.
        return {180: set(range(1, 10)), 170: set(range(1, 5))}[self.cutoff_s]


CASES = {
    "immediate": Case(delay_s=0),
    "delayed": Case(),
    "latest_four": Case(limit=4),
    "latest_two": Case(limit=2),
    "application_ahead": Case(app_ahead_s=30),
    "container_ahead": Case(container_ahead_s=30),
    "early_poll_cut": Case(cutoff_s=170),
    "after_window": Case(delay_s=240),
}


def _stream(case):
    lines = []
    for i, (t, checkout) in enumerate(STREAM):
        if t > WIDTH + case.delay_s:
            continue  # The backend has no future completions.
        row = {
            "message": "request complete",
            "http.req.id": f"synthetic-{i}",
            "session": "synthetic-session",
            "http.req.method": "POST" if checkout else "GET",
            "http.req.path": "/cart/checkout" if checkout else "/cart",
            "http.resp.status": 200,
            "http.resp.took_ms": 210 if checkout else 10,
            "timestamp": pinned._at((t + case.app_ahead_s) * 1000),
        }
        stamp = pinned._at((t + case.container_ahead_s) * 1000)
        lines.append(f"[{POD}/server] {stamp} {json.dumps(row)}")
    return lines


def _metrics(truth, shown):
    hit = len(truth & shown)
    return {
        "tp": hit,
        "fp": len(shown - truth),
        "fn": len(truth - shown),
        "recall": round(hit / len(truth), 4) if truth else None,
        "precision": round(hit / len(shown), 4) if shown else None,
    }


def _score(case, lines, result, *, moving, checkout):
    """Check the actual displayed identities and metadata before scoring them."""
    if result.status not in ("success", "no_data") or not isinstance(result.data, str):
        raise ValueError("upstream log query failed")
    body, footer = split_output(result.data)
    # Independent check of the pinned contract. The time filter uses the
    # container prefix, not the app timestamp. Display keeps the latest hits.
    start = case.delay_s if moving else 0
    candidates = [
        i
        for i, (t, order) in enumerate(STREAM[: len(lines)])
        if (not checkout or order)
        and start <= t + case.container_ahead_s <= start + WIDTH
    ]
    n = len(candidates)
    visible = candidates[-case.limit :]
    if n > case.limit:
        display = f"latest {case.limit} of {n} filtered logs ({n - case.limit} omitted)"
    else:
        display = f"all {n} " + ("filtered " if n != len(lines) else "") + "logs"
    payloads = [s.split(" ", 2)[2] for s in lines]
    if (
        body.splitlines() != [payloads[i] for i in visible]
        or (result.status == "success") != bool(visible)
        or f"Display: Showing {display}" not in footer.splitlines()
        or f"Total logs found before filtering: {len(lines)}" not in footer.splitlines()
    ):
        raise ValueError("unexpected displayed requests or counts")
    by_id = {
        json.loads(payload)["http.req.id"]: i for i, payload in enumerate(payloads)
    }
    shown = {by_id[json.loads(line)["http.req.id"]] for line in body.splitlines()}
    truth = case.truth()
    return {
        "shown": len(shown),
        "omitted_by_limit": n - len(shown),
        "all": _metrics(truth, shown),
        "checkout": _metrics(truth & ORDERS, shown & ORDERS),
    }


def run_case(api, case):
    lines = _stream(case)
    now = int(pinned.BASE.timestamp()) + WIDTH + case.delay_s

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(now, tz)

    def fake_fetch(_params, previous):
        return api._parse_kubectl_logs(None, "" if previous else "\n".join(lines))

    # Only bind clocks in the verified, isolated module dictionaries. Keep
    # the original relative-time calculation and the real query/limit code.
    arms = {}
    backend = SimpleNamespace(_fetch_kubectl_logs=fake_fetch)
    with (
        patch.dict(
            api.process_timestamps_to_int.__globals__,
            time=SimpleNamespace(time=lambda: now),
        ),
        patch.dict(api.fetch_pod_logs.__globals__, datetime=Clock),
    ):
        for window in ("moving", "fixed"):
            moving = window == "moving"
            for checkout in (False, True):
                params = api.FetchPodLogsParams(
                    namespace="boutique",
                    pod_name=POD,
                    start_time=f"-{WIDTH}" if moving else pinned._at(0),
                    end_time=None if moving else pinned._at(WIDTH * 1000),
                    filter="/cart/checkout" if checkout else "request complete",
                    limit=case.limit,
                )
                result = api.fetch_pod_logs(backend, params)
                name = window + ("_checkout" if checkout else "")
                arms[name] = _score(
                    case, lines, result, moving=moving, checkout=checkout
                )
    return {**vars(case), "arms": arms}


def reproduce(source):
    api = pinned._load(source)
    return {
        "sha": pinned.SHA,
        "synthetic": True,
        "width_s": WIDTH,
        "cases": {name: run_case(api, case) for name, case in CASES.items()},
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument(
        "--source", type=Path, help="Local root with the verified Holmes files"
    )
    inputs.add_argument(
        "--installed", action="store_true", help="Use the pinned local installation"
    )
    args = parser.parse_args(argv)
    try:
        result = reproduce(pinned.installed_root() if args.installed else args.source)
    except (ValueError, OSError, ImportError) as exc:
        parser.exit(
            2,
            f"Reproduction incomplete ({type(exc).__name__}). Check pins, dependencies and displayed rows.\n",
        )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
