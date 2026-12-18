"""Check paired log bounds against the pinned filter, with only synthetic rows passed to upstream."""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (0, 1)]

import log_dispatch_coverage as audit

from scripts import log_window_repro as pinned
from triage import holmes_io, log_pages, log_preview, log_time, query_review

NS = log_time.NS


def _require(ok):
    if not ok:
        raise ValueError("inconsistent paired log replay")


def _probe(api, start, end, when):
    """Freeze the filter at the recorded query second. Never run an archived filter expression."""
    api.process_timestamps_to_int.__globals__["time"] = SimpleNamespace(
        time=lambda: when
    )
    lower, upper = api.process_timestamps_to_int(start, end, 3600)
    params = api.FetchPodLogsParams(
        namespace="boutique",
        pod_name="frontend-synthetic",
        start_time=start,
        end_time=end,
    )
    edges = (lower * 1000 - 1, lower * 1000, upper * 1000, upper * 1000 + 1)
    samples = [
        api.StructuredLog(timestamp_ms=t, container="test", content="synthetic")
        for t in edges
    ]
    selected, n, *_ = api.filter_logs(samples, params)
    _require(n == 2 and [x.timestamp_ms for x in selected] == list(edges[1:3]))
    return lower * NS, upper * NS


def _timestamps(body, footer, params, call):
    """Count only explicit application timestamps. No assumption of a shared container clock."""
    if not (
        body
        and log_pages._source(footer, params)
        and log_pages.archived_output(call, body, footer, params)
    ):
        return []
    if not log_pages._counts(params, body, footer):
        return []
    _require(
        f"- Pod: {params['pod_name']}" in footer.splitlines()
        and f"- Namespace: {params['namespace']}" in footer.splitlines()
    )
    stamps = []
    for line in body.splitlines():
        obj = query_review._object(line.removeprefix(f"{params['pod_name']}/server: "))
        if obj and (stamp := log_time.timestamp_ns(obj.get("timestamp"))) is not None:
            stamps.append(stamp)
    return stamps


def _trace(api, messages, calls):
    requests, replies = holmes_io.completed_tools(messages)
    saved = {c["tool_call_id"]: c for c in calls}
    _require(len(calls) == len(saved) and saved.keys() == requests.keys())
    for n, (cid, request) in enumerate(requests.items(), 1):
        fn = request["function"]
        if fn["name"] != "fetch_pod_logs":
            continue
        call = saved[cid]
        status, evidence = audit._outcome(call, request, replies[cid])
        if status not in ("success", "no_data"):
            continue
        args = query_review._object(fn["arguments"])
        start, end = args.get("start_time"), args.get("end_time")
        if not (
            isinstance(start, str) and re.fullmatch(r"-[1-9][0-9]{0,4}", start) and end
        ):
            continue
        _require(evidence == "strict")
        body, footer = log_preview.split_output(
            call["result"]["data"].replace("\r\n", "\n")
        )
        (clock,) = re.findall(r"(?m)^- Query executed at: (\S+) \(UTC\)$", footer)
        now = log_time.timestamp_ns(clock)
        _require(now and now % NS == 0)
        lower, upper = _probe(api, start, end, now // NS)
        closed = log_pages._time_bounds(args, footer, True)
        clipped = log_pages._time_bounds(args, footer, False)
        spans = _timestamps(body, footer, args, call)
        allowed = log_pages.visible_times(args, footer, spans)
        expected = {s for s in spans if lower <= s <= min(upper, now)}
        yield {
            "issued": n,
            "status": status,
            "end": "relative" if end.startswith("-") else "absolute",
            "closed": upper <= now,
            "closed_agrees": (
                closed is None
                if upper > now
                else bool(closed and closed[:2] == (lower, upper))
            ),
            "bounds_agree": bool(clipped and clipped[:2] == (lower, min(upper, now))),
            "stamped_rows": len(spans),
            "accepted": sum(s in allowed for s in spans),
            "missed": sum(s not in allowed and s in expected for s in spans),
            "extra": sum(s in allowed and s not in expected for s in spans),
        }


def _controls(api):
    clock = "2027-02-03T03:05:20Z"
    now = log_time.timestamp_ns(clock) // NS
    anchor = "2027-02-03T03:04:50Z"
    comparisons = []
    for start, end in (
        ("-60", "-30"),
        ("-30", "-60"),
        ("-60", anchor),
        (anchor, "-60"),
        ("-60", "2027-02-03T04:04:50+01:00"),
        (-60, anchor),
    ):
        footer = f"- Query executed at: {clock} (UTC)\n- Log time range: {start} (UTC) to {end} (UTC)"
        bounds = log_pages._time_bounds(
            {"start_time": start, "end_time": end}, footer, True
        )
        same = _probe(api, start, end, now)
        earlier = _probe(api, start, end, now - 1)
        comparisons.append(
            {
                "matched": bool(bounds and bounds[:2] == same),
                "offsets_seconds": [(point // NS) - now for point in same],
                "moved_if_filter_clock_earlier": earlier != same,
            }
        )
    return comparisons


def run(source):
    api = pinned._load(source)
    groups = {
        "pilots": (audit.pilots._tools(raw) for _, raw in audit.pilots._verified()),
        "learning_and_incident": audit.archive._records(),
    }
    rows = [
        {"source": name, "trace": i, **row}
        for name, records in groups.items()
        for i, (messages, calls) in enumerate(records, 1)
        for row in _trace(api, messages, calls)
    ]
    _require(Counter(r["end"] for r in rows) == {"relative": 5, "absolute": 21})
    fields = (
        "closed",
        "closed_agrees",
        "bounds_agree",
        "stamped_rows",
        "accepted",
        "missed",
        "extra",
    )
    return {
        "sha": pinned.SHA,
        "cases": len(rows),
        "synthetic_edge_rows": 4 * len(rows),
        "separate_clock_controls": _controls(api),
        "counts": {k: sum(row[k] for row in rows) for k in fields},
        "pages": rows,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", type=Path, required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(run(args.source), sort_keys=True))
    except Exception:  # noqa: BLE001 - a failed input check may include private values
        sys.exit("Could not verify the recorded log bounds.")
