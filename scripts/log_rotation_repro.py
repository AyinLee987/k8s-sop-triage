"""Four synthetic Holmes replies can agree across different retained log inputs.

Only this projection is modeled. The prefix eviction is a counterexample,
not a claim about kubelet retention or the rest of any real investigation.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from datetime import datetime
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import log_count_repro as counts
from scripts import log_window_repro as pinned
from scripts.log_stages_repro import POD
from triage.log_preview import split_output

_TOTAL = 8712
_END = 720_000
_NOW = 788_950
_OTHER = "synthetic diagnostic"
_EXPECTED = {"post": (273, 222), "path": (775, 641), "path_three": (101, 85), "post_three": (0, 0)}


class _Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls.fromtimestamp(pinned.BASE.timestamp() + _NOW / 1000, tz)


def _events(n, first, spacing, method, ms):
    for at in range(first, first + n * spacing, spacing):
        payload = {
            "http.req.id": f"synthetic-{at}",
            "http.req.method": method,
            "http.req.path": "/cart",
            "http.resp.bytes": 0,
            "http.resp.status": 302 if method == "POST" else 200,
            "http.resp.took_ms": ms,
            "message": "request complete",
            "session": f"synthetic-session-{at}",
            "severity": "debug",
            "timestamp": pinned._at(at),
        }
        yield at, json.dumps(payload, sort_keys=True, separators=(",", ":"))


@dataclass(frozen=True, repr=False)
class _Snapshot:
    wire: str
    requests: tuple[counts._Row, ...]


def _snapshot(rows, *, pod=POD, total=_TOTAL):
    if (
        len(rows) != total
        or not 0 < rows[0][0] < rows[-1][0] < _NOW
        or any(a[0] >= b[0] for a, b in pairwise(rows))
    ):
        raise ValueError("unexpected synthetic retention or time order")
    wire = "\n".join(f"[{pod}/server] {pinned._at(at)} {text}" for at, text in rows)
    requests = tuple(counts._parse(at, text) for at, text in rows if text != _OTHER)
    return _Snapshot(wire, requests)


def _snapshots():
    # In the window, all delayed GETs precede the final POST. The last
    # ordinary GET is identical in every read. Request IDs are unique.
    prefix = [*_events(85, 1000, 500, "GET", 150), *_events(222, 50_000, 500, "POST", 1)]
    carts = list(_events(641, 170_000, 850, "GET", 12))
    outside = [
        *_events(51, 721_000, 300, "POST", 1),
        *_events(16, 739_000, 300, "GET", 150),
        *_events(67, 747_000, 500, "GET", 12),
    ]
    n = len(prefix)
    background = [(170_001 + 70 * i, _OTHER) for i in range(_TOTAL - n - len(carts) - len(outside))]
    stable_carts = [(at, _OTHER) for at, _ in carts[:n]] + carts[n:]
    stable = prefix + sorted(stable_carts + background) + outside
    retained = sorted(carts + background) + outside
    # The two reads straddle a burst of diagnostic lines in the same
    # serialized clock second. No new in-window records are inserted.
    appended = [(788_003 + 3 * i, _OTHER) for i in range(n)]
    return _snapshot(stable), _snapshot(prefix + retained), _snapshot(retained + appended)


def _query(api, snapshot, name, *, pod=POD, end=_END, total=_TOTAL, limit=1):
    if type(limit) is not int or limit <= 0:
        raise ValueError("invalid display limit")
    params = api.FetchPodLogsParams(
        namespace="boutique",
        pod_name=pod,
        start_time=pinned._at(0),
        end_time=pinned._at(end),
        filter=counts.QUERIES[name],
        limit=limit,
    )

    reads = []

    def fetch(_params, previous):
        if not previous:
            reads.append(_params.model_dump())
        return api._parse_kubectl_logs(None, "" if previous else snapshot.wire)

    with patch.dict(api.add_metadata.__globals__, datetime=_Clock):
        result = api.fetch_pod_logs(SimpleNamespace(_fetch_kubectl_logs=fetch), params)
    if result.status not in ("success", "no_data") or not isinstance(result.data, str):
        raise ValueError("synthetic fetch failed")
    body, footer = split_output(result.data)
    # Verify the real page against a structured count for the exact synthetic
    # schema. A regex over arbitrary input does not have these guarantees.
    matched = [
        r
        for r in snapshot.requests
        if r.path == "/cart"
        and (name.startswith("path") or r.method == "POST")
        and (not name.endswith("_three") or 100 <= r.ms <= 999)
    ]
    window = [r for r in matched if 0 <= r.at <= end]
    display = (
        f"latest {limit:,} of {len(window):,} filtered logs ({len(window) - limit:,} omitted)"
        if len(window) > limit
        else f"all {len(window):,} " + ("logs" if len(window) == total else "filtered logs")
    )
    if (
        reads != [params.model_dump()]
        or result.params != params.model_dump()
        or result.status != ("success" if window else "no_data")
        or body.splitlines() != [r.text for r in window[-limit:]]
        or re.findall(r"(?m)^Total logs found before filtering: (.*)$", footer) != [f"{total:,}"]
        or re.findall(r"Matched: ([0-9,]+) logs", footer) != [f"{len(matched):,}"]
        or re.findall(r"(?m)^Display: Showing (.*)$", footer) != [display]
    ):
        raise ValueError("pinned page and structured input disagree")
    reply = json.dumps(vars(result), sort_keys=True, allow_nan=False)
    return reply, (len(matched), len(window)), body


def _world(api, early, late):
    # Query numbers cannot order independently acquired concurrent reads.
    # Only the first two here use the pre-eviction snapshot.
    reads = (("post", early), ("path_three", early), ("path", late), ("post_three", late))
    pages = {name: _query(api, snapshot, name) for name, snapshot in reads}
    if {name: page[1] for name, page in pages.items()} != _EXPECTED:
        raise ValueError("unexpected synthetic query counts")
    # Repeat POST on exactly the retained input used for the path query.
    # Another independent live fetch would not provide this guarantee.
    _, (_, shared_post), _ = _query(api, late, "post")
    window = [r for r in late.requests if 0 <= r.at <= _END and r.path == "/cart"]
    get = sum(r.method == "GET" for r in window)
    path_count = pages["path"][1][1]
    if path_count - shared_post != get:
        raise ValueError("shared-input count failed")
    return pages, {
        "post_witness_in_path_input": any(r.text == pages["post"][2] for r in window),
        "shared_post": shared_post,
        "shared_path_minus_post": path_count - shared_post,
        "structured_get": get,
    }


def reproduce(source):
    api = pinned._load(source)
    stable, early, late = _snapshots()
    left, fixed = _world(api, stable, stable)
    right, rolling = _world(api, early, late)
    if (
        left != right
        or (fixed["structured_get"], rolling["structured_get"]) != (419, 641)
        or not fixed["post_witness_in_path_input"]
        or rolling["post_witness_in_path_input"]
    ):
        raise ValueError("counterexample did not preserve all four complete replies")
    return {
        "synthetic": True,
        "input_rows": _TOTAL,
        "window_seconds": _END // 1000,
        "same_four_replies": left == right,
        "queries": {
            name: {"matched": matched, "in_window": n, "shown": len(body.splitlines())}
            for name, (_, (matched, n), body) in left.items()
        },
        "path_minus_post": left["path"][1][1] - left["post"][1][1],
        "stable": fixed,
        "rotated": rolling,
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
