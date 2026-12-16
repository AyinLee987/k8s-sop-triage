"""Compare identical synthetic log pages whose nearest container timestamps differ."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import log_window_repro as pinned
from scripts.log_stages_repro import POD, _Clock
from triage.log_precision import MODE

BASE_MS = int(pinned.BASE.timestamp()) * 1000
_TEXT = "synthetic event"


def _lines(points):
    return "\n".join(
        f"[{POD}/server] " + ("" if t is None else pinned._at(t) + " ") + _TEXT for t in points
    )


def _relative(rows):
    return [None if r.timestamp_ms is None else r.timestamp_ms - BASE_MS for r in rows]


def trial(api, previous, current, *, start=0, end=1000, limit=1):
    """In-memory only. Use one isolated pinned API per concurrent caller.

    Input retains original parsed objects in merge order, before in-place sorting.
    Its timestamp_ms is absolute. Applied bounds and kept timestamps are relative.
    """
    if (
        type(previous) is not tuple
        or type(current) is not tuple
        or any(t is not None and type(t) is not int for t in previous + current)
        or type(start) is not int
        or type(end) is not int
        or (limit is not None and (type(limit) is not int or limit < 1))
    ):
        raise ValueError("invalid synthetic query")
    params = {
        "namespace": "boutique",
        "pod_name": POD,
        "filter": _TEXT,
        "exclude_filter": None,
        "start_time": pinned._at(start),
        "end_time": pinned._at(end),
        "limit": limit,
    }
    streams = {True: _lines(previous), False: _lines(current)}
    captured = {}

    def fetch(_params, previous):
        return api._parse_kubectl_logs(None, streams[previous])

    def bounds(**kwargs):
        window = api.TimeFilter(**kwargs)
        captured["applied"] = [window.start_ms - BASE_MS, window.end_ms - BASE_MS]
        return window

    def observe(logs, params):
        captured["input"] = list(logs)
        outcome = api.filter_logs(logs, params)
        shown, eligible, *flags = outcome
        if any(flags):
            raise ValueError("unexpected synthetic text filtering")
        captured.update(kept=_relative(shown), eligible=eligible)
        return outcome

    # Observe the actual TimeFilter instance and the very call used to render
    # the page. Never reconstruct the bounds from printed query parameters.
    namespace = api.fetch_pod_logs.__globals__
    with patch.dict(namespace, datetime=_Clock, TimeFilter=bounds, filter_logs=observe):
        result = api.fetch_pod_logs(
            SimpleNamespace(_fetch_kubectl_logs=fetch), api.FetchPodLogsParams(**params)
        )
    if result.status not in ("success", "no_data") or "applied" not in captured:
        raise ValueError("unexpected synthetic log result")
    eligible = captured["eligible"]
    shown = len(captured["kept"])
    if (
        result.params != params
        or _relative(captured["input"]) != list(previous + current)
        or not 0 <= eligible <= len(captured["input"])
        or shown != (eligible if limit is None else min(eligible, limit))
        or result.status != ("success" if shown else "no_data")
        or not isinstance(result.data, str)
        or result.data.splitlines().count(_TEXT) != shown
    ):
        raise ValueError("synthetic log observations disagree")
    return {**captured, "params": params, "page": result.data, "status": result.status}


def _compare(pair, applied, expected, same):
    # Each expected cell is (before-limit count, actual timestamps shown).
    left, right = pair
    identical = left["page"].encode("utf8") == right["page"].encode("utf8")
    if (
        identical != same
        or any(row["applied"] != applied for row in pair)
        or [(r["eligible"], r["kept"]) for r in pair] != expected
    ):
        raise ValueError("unexpected synthetic log comparison")
    return {
        "same_page": identical,
        "applied_ms": applied,
        "eligible": [r["eligible"] for r in pair],
        "shown": [len(r["kept"]) for r in pair],
    }


def _controls(api):
    # One row from each source. A's nearest row is always before the
    # window, B's after. All four rows have exactly the same body.
    report = {}
    for name, worlds, wide, earlier, later in (
        ("direction", ((-50, 5100), (-4100, 1050)), 5000, [(1, [-50]), (0, [])], [(0, []), (1, [1050])]),
        (
            "coarse",
            ((-50, 1900), (-900, 1050)),
            1000,
            [(1, [-50]), (1, [-900])],
            [(1, [1900]), (1, [1050])],
        ),
    ):
        cases = report[name] = {}
        for key, window, expected, same in (
            ("initial", [0, 1000], [(0, []), (0, [])], True),
            ("earlier_1s", [-1000, 1000], earlier, name == "coarse"),
            ("later_1s", [0, 2000], later, name == "coarse"),
            ("both", [-wide, 1000 + wide], [(2, [worlds[0][1]]), (2, [1050])], True),
        ):
            pair = [trial(api, (a,), (b,), start=window[0], end=window[1]) for a, b in worlds]
            cases[key] = _compare(pair, window, expected, same)
            cases[key]["nearest_shown"] = [
                point in row["kept"] for point, row in zip((-50, 1050), pair, strict=True)
            ]
    return report


def _fractional(api):
    return [trial(api, (), (t,), start=500, end=830) for t in (620, 920)]


def reproduce(source):
    api = pinned._load(source)
    pairs = _controls(api)
    default = _compare(_fractional(api), [0, 0], [(0, []), (0, [])], True)
    pinned.install(api.filter_logs.__globals__)
    pinned.check_loaded(api)
    if pairs != _controls(api):
        raise ValueError("whole-second controls changed")
    corrected = _compare(_fractional(api), [500, 830], [(1, [620]), (0, [])], False)
    return {
        "version": 1,
        "sha": pinned.SHA,
        "synthetic": True,
        "limit": 1,
        "pairs": pairs,
        "whole_second_controls_unchanged": True,
        "fractional": {"default": default, MODE: corrected},
    }


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--source", required=True, type=Path)
    cli.add_argument("--out", required=True, type=Path)
    args = cli.parse_args(argv)
    try:
        if args.out.exists() or args.out.is_symlink():
            cli.error("use a new filename")
        report = reproduce(args.source)
        text = json.dumps(report, indent=2, allow_nan=False)
        with args.out.open("x", encoding="utf8", newline="\n") as dest:
            dest.write(text + "\n")
    except (ValueError, OSError, ImportError, TypeError, KeyError, AttributeError):
        cli.exit(2, "Cannot verify the synthetic log neighbors or write the report.\n")
    print(json.dumps({"pairs": len(report["pairs"]), "precision_modes": len(report["fractional"])}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
