"""Test exact edge probes with native Loki. Only aggregate checks leave this process."""

from __future__ import annotations

import argparse
import json
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlencode

from triage.log_window_preflight import MODES
from triage.redecision import require

from . import pod_boundaries as probe
from . import pod_edges
from .local_loki import VERSION, local_loki

NS = probe.NS
MS = probe.MS


def _at(ns):
    require(ns % MS == 0)
    sec, fraction = divmod(ns, NS)
    when = datetime.fromtimestamp(sec, UTC)
    return when.strftime("%Y-%m-%dT%H:%M:%S") + f".{fraction // MS:03d}Z"


def _decode(status, raw, pod, params):
    """Invalid/partial or over-disclosing responses fail the experiment."""
    require(status == 200)
    payload = json.loads(raw)
    require(payload["status"] == "success" and not payload.get("warnings"))
    data = payload["data"]
    require(data["resultType"] == "streams" and isinstance(data["result"], list))
    if not data["result"]:
        return False
    (sample,) = data["result"]
    require(sample["stream"] == {"pod": pod})
    (item,) = sample["values"]
    require(type(item) is list and len(item) == 2 and item[1] == "edge")
    ns = item[0]
    require(type(ns) is str and len(ns) == 19 and ns.isascii() and ns.isdigit())
    require(int(params["start"]) <= int(ns) < int(params["end"]))
    return True


def _check(server, spec):
    result = set()
    for side in spec["probes"]:
        params = side["params"]
        code, raw = server.http(spec["path"] + "?" + urlencode(params))
        if _decode(code, raw, spec["pod"], params):
            result.add((side["edge"], side["only"]))
    return result


def _streams(server, stamp, span, items):
    batch = []
    for pod, rows in items.items():
        labels = {
            "namespace": "boutique",
            "app": "frontend",
            "container": "server",
            "pod": pod,
            "filename": "synthetic-stream-label",
        }
        values = []
        for ns, record in rows:
            values.append([str(stamp - span + ns), json.dumps(record), {"source_tag": "synthetic-metadata"}])
        batch.append({"stream": labels, "values": values})
    status, _ = server.http("/loki/api/v1/push", {"streams": batch})
    require(status == 204)


def _record(**updates):
    row = json.loads(probe._line(0, 0, "sample", 12)[1])
    return {**row, "pod": "frontend-spoofed", **updates}


def check_edges(server, stamp, scope):
    span = probe.SPAN if scope == "cart" else 120 * NS
    base = {"start": _at(stamp - span), "end": _at(stamp), "scope": scope}
    rows = {}
    jobs = []
    for mode in MODES:
        spec = pod_edges.plan(**base, pod="frontend-check", mode=mode)
        for side in spec["probes"]:
            low, high = (int(side["params"][k]) - stamp + span for k in ("start", "end"))
            for hit in (False, True):
                pod = f"frontend-p{len(rows)}"
                offsets = (low - 1, low, high - 1, high) if hit else (low - 1, high)
                rows[pod] = [(n, _record()) for n in sorted(set(offsets))]
                jobs.append((pod, mode, {(side["edge"], side["only"])} if hit else set()))
    rows["frontend-filtered"] = [
        (0, _record(**{"http.req.method": "GET"})),
        (1, _record(session="x-readiness-probe")),
    ]
    jobs.append(("frontend-filtered", "upstream", {("left", "tool")} if scope == "alert" else set()))
    _streams(server, stamp, span, rows)
    for pod, mode, expected in jobs:
        spec = pod_edges.plan(**base, pod=pod, mode=mode)
        require(_check(server, spec) == expected)
    return len(jobs)


def compare_members(server, root, anchor):
    """Reconcile each marked side against full synthetic membership, not against the four totals."""
    apis = probe._modes(root)
    comparisons = hits = equal_counts = 0
    for i, phase in enumerate((0, NS // 2)):
        stamp = anchor - (11 - i) * 900 * NS + phase
        evidence = probe.compare(server, apis, stamp, phase)
        for key, items in probe._fixtures().items():
            offsets = {rid: ns for ns, rid, _ in items}
            for mode in MODES:
                spec = pod_edges.plan(
                    pod="frontend-" + key,
                    mode=mode,
                    scope="cart",
                    start=_at(stamp - probe.SPAN),
                    end=_at(stamp),
                )
                result = evidence[key]["upstream" if mode == "upstream" else "fixed_ms"]
                want = set()
                for side, field in (("tool", "tool_only"), ("metric", "loki_only")):
                    for rid in result[field]:
                        want.add(("left" if offsets[rid] < probe.SPAN // 2 else "right", side))
                actual = _check(server, spec)
                require(actual == want)
                comparisons += 1
                hits += int(bool(actual))
                equal_counts += int(bool(actual) and result["counts"] == evidence[key]["loki"])
    return {"compared": comparisons, "differing": hits, "same_counts_but_differing": equal_counts}


def verify(server, root=None):
    anchor = (time.time_ns() // NS - 30) * NS
    windows = 0
    total = 0
    for scope in ("alert", "cart"):
        for phase in (0, 1, 500, 999):
            total += check_edges(server, anchor - (8 - windows) * 900 * NS + phase * MS, scope)
            windows += 1
    report = {"loki": VERSION, "windows": windows, "pairs": total}
    if root is not None:
        report["membership"] = compare_members(server, root, anchor)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--loki", type=Path, required=True)
    parser.add_argument("--source", type=Path, help="Also compare individual requests to pinned Holmes")
    args = parser.parse_args()
    with local_loki(args.loki) as server:
        print(json.dumps(verify(server, args.source), sort_keys=True))
