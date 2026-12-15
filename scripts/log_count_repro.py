"""Compare complete pinned Holmes replies after changing one synthetic cart latency."""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import log_stages_repro as stages
from scripts import log_window_repro as pinned
from triage.holmes_io import parse_object
from triage.log_preview import split_output
from triage.request_sample import completion

DELAYS = (1, 2, 99, 100, 101, 999, 1000)
POST = "method.:.POST.,.http.req.path.:./cart.,.http.resp.bytes"
PATH = "path.:./cart.,.http.resp.bytes"
THREE = ".*took_ms.:[0-9]{3},"
QUERIES = {"post": POST, "path": PATH, "post_three": POST + THREE, "path_three": PATH + THREE}


@dataclass(frozen=True, repr=False)
class _Row:
    at: int
    text: str
    method: str
    path: str
    ms: int


def _parse(at, text):
    """Independent structured oracle for this fixture's exact completion schema."""
    row = parse_object(text)
    event = completion(row)
    if (
        event is None
        or row.get("message") != "request complete"
        or row.get("timestamp") != pinned._at(at)
        or any(type(row.get("http.resp." + name)) is not int for name in ("status", "bytes", "took_ms"))
        or row["http.resp.bytes"] < 0
        or event.status != (302 if (event.method, event.path) == ("POST", "/cart") else 200)
    ):
        raise ValueError("unexpected synthetic completion")
    return _Row(at, text, event.method, event.path, row["http.resp.took_ms"])


def _rows(delay):
    rows = []
    for i, (at, method, path, ms) in enumerate(
        (
            (-50, "POST", "/cart", 33),
            (250, "POST", "/cart", delay),
            (450, "GET", "/cart", 150),
            (750, "POST", "/cart", 1),
            (900, "POST", "/cart/checkout", 300),
        )
    ):
        payload = {
            "http.req.id": f"synthetic-{i}",
            "http.req.method": method,
            "http.req.path": path,
            "http.resp.bytes": 0,
            "http.resp.status": 302 if method == "POST" and path == "/cart" else 200,
            "http.resp.took_ms": ms,
            "message": "request complete",
            "severity": "debug",
            "session": f"synthetic-session-{i}",
            "timestamp": pinned._at(at),
        }
        rows.append(_parse(at, json.dumps(payload, sort_keys=True, separators=(",", ":"))))
    return rows


def _truth(rows):
    window = [r for r in rows if 0 <= r.at <= 1000 and r.path == "/cart"]
    posts = [r.ms for r in window if r.method == "POST"]
    return {
        "post": len(posts),
        "get": sum(r.method == "GET" for r in window),
        "post_eq_1": posts.count(1),
        "post_gt_1": sum(ms > 1 for ms in posts),
        "post_ge_100": sum(ms >= 100 for ms in posts),
        "post_three_digits": sum(100 <= ms <= 999 for ms in posts),
        "post_ge_1000": sum(ms >= 1000 for ms in posts),
        "max_post_ms": max(posts, default=0),
    }


def _query(api, rows, name, limit):
    params = api.FetchPodLogsParams(
        namespace="boutique",
        pod_name=stages.POD,
        start_time=pinned._at(0),
        end_time=pinned._at(1000),
        filter=QUERIES[name],
        limit=limit,
    )
    lines = "\n".join(f"[{stages.POD}/server] {pinned._at(r.at)} {r.text}" for r in rows)

    def fetch(_params, previous):
        return api._parse_kubectl_logs(None, "" if previous else lines)

    # Run the real parser, fetch, filters, limiter and metadata. Freeze the
    # synthetic clock identically across calls, including for empty results.
    with patch.dict(api.add_metadata.__globals__, datetime=stages._Clock):
        result = api.fetch_pod_logs(SimpleNamespace(_fetch_kubectl_logs=fetch), params)
    if result.status not in ("success", "no_data") or not isinstance(result.data, str):
        raise ValueError("pinned synthetic fetch failed")
    body, footer = split_output(result.data)
    matched = [
        r
        for r in rows
        if r.path == "/cart"
        and (name.startswith("path") or r.method == "POST")
        and (not name.endswith("_three") or 100 <= r.ms <= 999)
    ]
    window = [r for r in matched if 0 <= r.at <= 1000]
    shown = window[-limit:]
    omitted = len(window) - len(shown)
    display = (
        f"latest {limit} of {len(window)} filtered logs ({omitted} omitted)"
        if omitted
        else f"all {len(shown)} filtered logs"
    )
    if (
        result.params != params.model_dump()
        or result.status != ("success" if shown else "no_data")
        or body.splitlines() != [r.text for r in shown]
        or re.findall(r"Matched: ([0-9]+) logs", footer) != [str(len(matched))]
        or re.findall(r"(?m)^Total logs found before filtering: (.*)$", footer) != [str(len(rows))]
        or re.findall(r"(?m)^Display: Showing (.*)$", footer) != [display]
    ):
        raise ValueError("tool page disagrees with the strict synthetic counts")
    # Preserve every returned field for comparison, even if body lines match.
    reply = json.dumps(vars(result), sort_keys=True, allow_nan=False)
    counts = {
        "matched": len(matched),
        "in_window": len(window),
        "in_window_post": sum(r.method == "POST" for r in window),
        "shown": len(shown),
        "shown_post": sum(r.method == "POST" for r in shown),
        "omitted": omitted,
    }
    return reply, counts, [_parse(r.at, text) for r, text in zip(shown, body.splitlines(), strict=True)]


def reproduce(source):
    """Keep synthetic payloads and whole-response comparisons in memory only."""
    api = pinned._load(source)
    cases, baseline, controls = [], [], []
    for delay in DELAYS:
        rows = _rows(delay)
        truth = _truth(rows)
        results = {name: _query(api, rows, name, 1) for name in QUERIES}
        baseline.append(tuple(reply for reply, _, _ in results.values()))
        control, _, visible = _query(api, rows, "post", 2)
        controls.append(control)
        measured = _truth(visible)
        if measured != {**truth, "get": 0}:
            raise ValueError("limit-only control missed an in-window POST")
        cases.append(
            {
                "earlier_post_ms": delay,
                "truth": truth,
                "queries": {
                    name: {**counts, "same_as_1ms": reply == baseline[0][i]}
                    for i, (name, (reply, counts, _)) in enumerate(results.items())
                },
                "same_four_as_1ms": baseline[-1] == baseline[0],
                "limit_two": {**measured, "same_as_1ms": control == controls[0]},
            }
        )
    if (
        [c["earlier_post_ms"] for c in cases if c["same_four_as_1ms"]] != [1, 2, 99, 1000]
        or len(set(baseline)) != 4
        or len(set(controls)) != len(DELAYS)
    ):
        raise ValueError("counterfactual reply comparison failed")
    return {
        "synthetic": True,
        "distinct_four": len(set(baseline)),
        "distinct_limit_two": len(set(controls)),
        "cases": cases,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--out", type=Path, help="Create a new JSON file instead of writing to stdout")
    args = parser.parse_args(argv)
    try:
        result = json.dumps(reproduce(args.source), indent=2, allow_nan=False)
        if args.out:
            with args.out.open("x", encoding="utf-8") as out:
                out.write(result + "\n")
        else:
            print(result)
    except (ValueError, OSError, ImportError) as exc:
        parser.exit(
            2, f"Reproduction incomplete ({type(exc).__name__}). Check source, dependencies and output.\n"
        )


if __name__ == "__main__":
    main()
