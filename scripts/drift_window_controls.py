"""Check issue-time window predictions against both pinned executors on synthetic inputs."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import log_window_repro as pinned
from triage import log_observer
from triage import log_window_preflight as pre
from triage.redecision import require


def executors(source):
    upstream, fixed = (pinned._load(source) for _ in range(2))
    pinned.install(fixed.filter_logs.__globals__)
    pinned.check_loaded(fixed)
    return dict(zip(pre.MODES, (upstream, fixed), strict=True))


def verify_clock(api, window, *, start, end, rows=()):
    # No filter strings or archived commands enter this path.
    params = api.FetchPodLogsParams(
        namespace="boutique", pod_name="frontend-synthetic", start_time=start, end_time=end, limit=20
    )
    seen = []

    def observed(**kwargs):
        bounds = api.TimeFilter(**kwargs)
        seen.append((bounds.start_ms, bounds.end_ms))
        return bounds

    logs = [api.StructuredLog(timestamp_ms=stamp, container="server", content="x") for stamp in rows]
    result = log_observer._local(api.filter_logs, TimeFilter=observed)(logs, params)
    require(seen == [window.effective])
    lower, upper = seen[0]
    a, b = window.requested
    require(window.disjoint == (max(a, lower) > min(b, upper)))
    times = [row.timestamp_ms for row in result[0]]
    require(times == sorted((v for v in rows if not v or lower <= v <= upper), key=lambda x: x or 0))
    return times


def reproduce(source):
    base = int(pinned.BASE.timestamp()) * 1000

    def params(a, b, offset=0):
        return {
            "namespace": "boutique",
            "pod_name": "frontend-synthetic",
            "start_time": pinned._at(a, offset),
            "end_time": pinned._at(b, offset),
            "filter": None,
            "exclude_filter": None,
            "limit": 20,
        }

    cases = [
        ("empty", params(500, 830), [581]),
        ("swap", params(500, 830), [0, 581]),
        ("touch", params(0, 830), [0, 581, 830, 831]),
        ("end", params(500, 1000), [0, 581, 1000, 1001]),
        ("cross", params(998, 1001), [0, 997, 998, 1000, 1001, 1002]),
        ("full", params(0, 1000), [0, 500, 1000, 1001]),
        ("offset", params(500, 830, 8), [0, 499, 500, 830, 831]),
        ("missing", params(500, 830, -5), [None, 581]),
        ("retry", params(500, 830), [900]),
        ("expand", params(400, 950), [900]),
        ("new", params(400, 950), [0, 900]),
        ("wider", params(0, 1000), [900]),
    ]
    both = {}
    for mode, api in executors(source).items():
        result = {}
        for name, p, rows in cases:
            projected = pre.predict(p, mode=mode)
            require(projected is not None)
            out = verify_clock(
                api,
                projected,
                start=p["start_time"],
                end=p["end_time"],
                rows=[None if v is None else base + v for v in rows],
            )
            result[name] = {
                **projected.offsets(),
                "disjoint": projected.disjoint,
                "shown": [None if v is None else v - base for v in out],
            }
        require(not result["touch"]["disjoint"] and not result["cross"]["disjoint"])
        require(result["retry"]["shown"] == [] and result["wider"]["shown"] == [900])
        unchanged = pre.expansion(params(500, 830), params(400, 950), mode=mode) == "unchanged"
        require(unchanged == (mode == pre.UPSTREAM) == (result["expand"]["shown"] == []))
        require(result["new"]["shown"] == ([0] if unchanged else [900]))
        require(result["swap"]["shown"] == ([0] if unchanged else [581]))
        require(result["missing"]["shown"] == ([None] if unchanged else [None, 581]))
        both[mode] = result
    return {"sha": pinned.SHA, "pairs": len(cases), "synthetic": True, "results": both}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    print(json.dumps(reproduce(parser.parse_args().source), sort_keys=True))
