"""Cross-check fixed Holmes exports against Loki using the same synthetic five-Pod inputs."""

from __future__ import annotations

import argparse
import json
import time
from collections import Counter
from hashlib import sha256
from pathlib import Path

from scripts import log_budget_limits as bounds
from scripts.log_budget_limits import lab, preflight
from triage.redecision import require

from . import pod_slow_repro as native
from .local_loki import VERSION, local_loki


def _snapshots(swap, extra):
    data = bounds.replicas(low=swap, within=swap)
    if extra:
        # A non-candidate stays a non-candidate, yet crosses 180 ms.
        key = "r2x" if swap else "q6k"
        old = data[key]
        row = old.requests[102]
        require(row.ms == 12 and row.at < lab.source._END)
        rows = [(r.at, r.text) for r in old.requests]
        rows[102] = (row.at, row.text.replace('"http.resp.took_ms":12,', '"http.resp.took_ms":1000,'))
        rows.append((780000, lab.source._OTHER))
        data[key] = lab.source._snapshot(rows, pod="frontend-" + key, total=len(rows))
        require(data[key].requests[102].ms == 1000)
    return data


def _streams(inputs, stamp):
    # Preserve JSON, time order and every offset. Shift only Loki's ingestion
    # stamps into its accepted retention interval. None lie on the left edge.
    streams = {}
    for key, snapshot in inputs.items():
        pod = "frontend-" + key
        parsed = [(r.at, r.text) for r in snapshot.requests] + [(780000, lab.source._OTHER)]
        values = []
        for line, (at, text) in zip(snapshot.wire.splitlines(), parsed, strict=True):
            require(line == f"[{pod}/server] {lab.source.pinned._at(at)} {text}" and at > 0)
            values.append([str(stamp + (at - lab.source._END) * 10**6), text])
        streams[pod] = values
    return streams


def _holmes(api, snapshots, original):
    first = tuple(lab._read(api, k, snapshots[k], three)[0] for k, three in lab._ORDER)
    require(first == original)
    outputs = {}
    for issued, limit in bounds._COORDS:
        key, _ = lab._ORDER[issued - 1]
        outcome = bounds._outcome(api, first, snapshots, issued, limit)
        # Each fixed query independently validates all displayed rows and their order.
        outputs[key] = outcome
    return outputs


def _loki(server, stamp, snapshots, exports):
    streams = _streams(snapshots, stamp)
    native._push(server, streams)
    require(
        server.query(native._RAW.replace("[12m]", "[14m]"), stamp + 70 * native.SECOND)
        == [sum(map(len, streams.values()))]
    )
    require(server.query(native._RAW, stamp) == [8184])
    require(native._read(server, stamp, "alert") == {"pods": {}, "unassigned": None})
    view = native._read(server, stamp, "cart")
    require(view["unassigned"] is None and view["pods"].keys() == streams.keys())
    for key, snap in snapshots.items():
        row = view["pods"]["frontend-" + key]
        total, candidates, _, witnesses, slow = lab._counts(snap)
        require(
            (row["total"], row["three"], row["three_slow"], row["slow"])
            == (total, candidates, witnesses, slow)
        )
        if key in exports:
            require(
                exports[key]
                == {"rows": row["three"], "slow": row["three_slow"], "proves": row["three_over_five_percent"]}
            )
    return view["pods"]


def _numbers(view):
    return {k: (v["total"], v["slow"]) for k, v in view.items()}


def run(api, server):
    original = preflight._pages(api, "base")
    require(sha256(lab._ticket(original).encode()).hexdigest() == preflight.applications._DIGEST["initial"])
    end = (time.time_ns() // native.SECOND - 120) * native.SECOND
    report = {}
    baseline = {}
    for i, (name, swap, extra) in enumerate(
        (("A", False, False), ("B", True, False), ("A_plus", False, True), ("B_plus", True, True))
    ):
        data = _snapshots(swap, extra)
        exports = _holmes(api, data, original)
        view = _loki(server, end - (3 - i) * 900 * native.SECOND, data, exports)
        hist = Counter(r.ms for s in data.values() for r in bounds._window(s))
        if not swap:
            baseline[extra] = hist
        else:
            require(hist == baseline[extra])
        possible = [k for k, v in exports.items() if v["proves"]]
        require(possible == (["q6k"] if swap else ["r2x"]))
        report[name] = {"counts": view, "demonstrated_by_export": possible}
    require(_numbers(report["A"]["counts"]) != _numbers(report["B"]["counts"]))
    require(_numbers(report["A_plus"]["counts"]) == _numbers(report["B_plus"]["counts"]))
    return {"loki": VERSION, "holmes": lab.source.pinned.SHA, "cases": report}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--loki", type=Path, required=True)
    parser.add_argument("--source", type=Path, required=True)
    args = parser.parse_args()
    api = lab.source.pinned._load(args.source)
    with local_loki(args.loki) as server:
        print(json.dumps(run(api, server), sort_keys=True))
