"""Reproduce distinct filtering times with identical printed log pages. No external fetches."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import log_stages_repro as stages
from scripts import log_window_repro as pinned
from triage.redecision import require


def _read(api, *, filtered, printed, excluded):
    """Only replace the two clocks in the isolated, hash-verified implementation."""
    base = int(pinned.BASE.timestamp())
    require(filtered <= printed)
    params = {
        "namespace": "boutique",
        "pod_name": stages.POD,
        "start_time": "-60",
        "end_time": None,
        "filter": "example",
        "exclude_filter": "example" if excluded else None,
        "limit": 10,
    }

    class DisplayClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(base + printed, tz)

    actual = []
    normalize = api.process_timestamps_to_int

    def observe(*args, **kwargs):
        low, high = normalize(*args, **kwargs)
        actual.append((low - base, high - base))
        return low, high

    with (
        patch.dict(normalize.__globals__, time=SimpleNamespace(time=lambda: base + filtered)),
        patch.dict(api.filter_logs.__globals__, process_timestamps_to_int=observe),
    ):
        page = stages.render_wire(
            api, params, f"[{stages.POD}/server] {pinned._at(90_000)} example", clock=DisplayClock
        )
    require(actual == [(filtered - 60, filtered)])
    require(page[1] == ("no_data" if excluded else "success"))
    require(f"Query executed at: {pinned._at(printed * 1000).replace('.000Z', 'Z')} (UTC)" in page[2])
    return actual[0], page


def reproduce(source):
    api = pinned._load(source)
    same, shifts = [], []
    for t1, t2 in ((120, 123), (120, 122)):
        a, empty = _read(api, filtered=t1, printed=120, excluded=True)
        b, reopened = _read(api, filtered=t2, printed=123, excluded=False)
        same.append((empty, reopened))
        shifts.append(b[1] - a[1])
    require(same[0] == same[1] and shifts == [3, 2])
    return {"same_pages": True, "footer_gap_seconds": 3, "observed_filter_shifts_seconds": shifts}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--source", required=True, type=Path)
    print(json.dumps(reproduce(cli.parse_args().source)))
