"""Probe native Loki and pinned Holmes boundaries with public synthetic request identities."""

from __future__ import annotations

import argparse
import json
import time
from decimal import Decimal
from pathlib import Path

from scripts import log_rotation_repro as source
from scripts import log_stages_repro as demo
from triage import log_preview
from triage.redecision import require

from . import pod_slow
from . import pod_slow_repro as native
from .local_loki import VERSION, local_loki

NS = 10**9
MS = 10**6
SPAN = 720 * NS
OFFSETS = (-MS, -MS // 2, -1, 0, 1, MS // 2, MS)


def _iso(ns):
    sec, frac = divmod(ns, NS)
    return source.pinned._at(1000 * sec).split(".")[0] + f".{frac:09d}Z"


def _fixtures():
    # (Offset from nominal left edge, identifier, integer duration).
    common = [(i * NS, f"i{i}", 180 if i == 1 else 12) for i in range(1, 20)]
    probes = [
        (at + d, f"{label}{i}", 180) for label, at in (("l", 0), ("r", SPAN)) for i, d in enumerate(OFFSETS)
    ]
    return {
        "edges": probes,
        "left": [(0, "left", 12), *common],
        "right": [*common, (SPAN + MS // 2, "after", 12)],
        "clear": [*common, (SPAN + MS, "after", 12)],
        "swap": [(-NS // 4, "earlier", 180), (SPAN - NS // 4, "later", 180)],
        "flip": [(-NS // 4, "earlier", 179), *common, (SPAN - NS // 4, "later", 180)],
    }


def _line(origin, offset, rid, ms):
    clock = _iso(origin + offset)
    row = {
        "http.req.id": rid,
        "http.req.method": "POST",
        "http.req.path": "/cart",
        "http.resp.bytes": 0,
        "http.resp.status": 302,
        "http.resp.took_ms": ms,
        "message": "request complete",
        "session": "synthetic",
        "severity": "debug",
        "timestamp": clock,
    }
    return clock, json.dumps(row, sort_keys=True, separators=(",", ":"))


def _counts(rows):
    return {
        "total": len(rows),
        "three": sum(100 <= v < 1000 for v in rows.values()),
        "slow": sum(v >= 180 for v in rows.values()),
        "three_slow": sum(180 <= v < 1000 for v in rows.values()),
    }


def _holmes(api, origin, pod, items):
    wire = "\n".join(f"[{pod}/server] " + " ".join(_line(origin, *item)) for item in items)
    parsed = api._parse_kubectl_logs(None, wire).logs
    require(len(parsed) == len(items))
    base = int(source.pinned.BASE.timestamp()) * 1000
    for record, (offset, _, _) in zip(parsed, items, strict=True):
        require(record.timestamp_ms == base + (origin + offset) // MS)
    selections = []
    for key in ("post", "post_three"):
        params = {
            "namespace": "boutique",
            "pod_name": pod,
            "filter": source.counts.QUERIES[key],
            "exclude_filter": None,
            "start_time": _iso(origin),
            "end_time": _iso(origin + SPAN),
            "limit": 50,
        }
        _, status, raw = demo.render_wire(api, params, wire, clock=source._Clock)
        text = log_preview.split_output(raw)[0]
        rows = [json.loads(line) for line in text.splitlines()]
        require(len(rows) < 50 and status == ("success" if rows else "no_data"))
        chosen = {r["http.req.id"]: r["http.resp.took_ms"] for r in rows}
        require(len(rows) == len(chosen))
        selections.append(chosen)
    all_rows, candidates = selections
    require({k: v for k, v in all_rows.items() if 100 <= v < 1000} == candidates)
    return all_rows


def _read_members(server, stamp, streams, ids):
    """Literal synthetic witnesses in the same instant query, never a request ID index."""
    query = pod_slow.expressions("cart")["total"]
    require(query.count('|= "request complete"') == 1)
    members = {pod: set() for pod in streams}
    for rid in sorted(ids):
        # Generated internally by _fixtures. No external filter input.
        require(rid.isascii() and rid.isalnum())
        expr = query.replace('|= "request complete"', f'|= `"http.req.id":"{rid}"` |= "request complete"')
        for sample in server.vector(expr, stamp):
            labels = sample["metric"]
            pod = labels["pod"]
            at, value = sample["value"]
            require(set(labels) == {"pod"} and pod in members and rid not in members[pod])
            require(Decimal(str(at)) * NS == stamp and float(value) == 1)
            members[pod].add(rid)
    return members


def compare(server, apis, stamp, phase):
    origin = 2 * NS + phase
    streams = {}
    cases = _fixtures()
    for key, items in cases.items():
        streams["frontend-" + key] = [
            [str(stamp - SPAN + d), _line(origin, d, rid, ms)[1]] for d, rid, ms in items
        ]
    native._push(server, streams)
    require(
        server.query(native._RAW.replace("[12m]", "[13m]"), stamp + NS) == [sum(map(len, streams.values()))]
    )
    counts = native._read(server, stamp, "cart")
    require(counts["unassigned"] is None and set(counts["pods"]) == set(streams))
    members = _read_members(server, stamp, streams, {rid for items in cases.values() for _, rid, _ in items})
    report = {}
    for name, items in cases.items():
        pod = "frontend-" + name
        loki = {rid: ms for d, rid, ms in items if rid in members[pod]}
        require(loki == {rid: ms for d, rid, ms in items if 0 < d <= SPAN})
        require(all(counts["pods"][pod][k] == v for k, v in _counts(loki).items()))
        row = {"loki": _counts(loki)}
        for mode, api in apis.items():
            selected = _holmes(api, origin, pod, items)
            shift = phase if mode == "upstream" else 0
            require(selected == {rid: ms for d, rid, ms in items if -shift <= d < SPAN - shift + MS})
            row[mode] = {
                "counts": _counts(selected),
                "tool_only": sorted(selected.keys() - loki.keys()),
                "loki_only": sorted(loki.keys() - selected.keys()),
            }
        report[name] = row
    return report


def _modes(root):
    apis = {k: source.pinned._load(root) for k in ("upstream", "fixed_ms")}
    source.pinned.install(apis["fixed_ms"].filter_logs.__globals__)
    source.pinned.check_loaded(apis["fixed_ms"])
    return apis


def run(server, root):
    apis = _modes(root)
    end = (time.time_ns() // NS - 15) * NS
    return {
        "loki": VERSION,
        "sha": source.pinned.SHA,
        "whole": compare(server, apis, end - 900 * NS, 0),
        "half": compare(server, apis, end + NS // 2, NS // 2),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--loki", type=Path, required=True)
    parser.add_argument("--source", type=Path, required=True)
    args = parser.parse_args()
    with local_loki(args.loki) as server:
        print(json.dumps(run(server, args.source), sort_keys=True))
