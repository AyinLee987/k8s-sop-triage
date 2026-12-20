"""Compare all allowed cart visibility changes with actual Python Holmes filter calls."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from scripts import cart_write_filter_audit as audit
from scripts import log_window_repro as pinned
from triage import cart_write_filter
from triage import cart_write_repair as repair
from triage.redecision import require

BASE = int(pinned.BASE.timestamp()) * 1000
PATTERN = cart_write_filter.COMPLETIONS


def _actual(api, rows, start, end, include, exclude, limit, mask):
    args = api.FetchPodLogsParams(
        namespace="boutique",
        pod_name="frontend-replay",
        start_time=pinned._at(start // 1000 * 1000 if mask & 4 else start),
        end_time=pinned._at((end + 999) // 1000 * 1000 if mask & 4 else end),
        filter=PATTERN if mask & 1 else include,
        exclude_filter=None if mask & 2 else exclude,
        limit=120 if mask & 8 else limit,
    )
    result = api.filter_logs(list(rows), args)
    require(not any(result[2:4]))
    return args.model_dump(), result


def verify(api, timed, start, end, include, exclude, limit):
    rows = [api.StructuredLog(timestamp_ms=BASE + t, container="server", content=text) for t, text in timed]
    ids = {id(row): i for i, row in enumerate(rows)}
    args, initial = _actual(api, rows, start, end, include, exclude, limit, 0)
    window = (BASE + start // 1000 * 1000, BASE + end // 1000 * 1000)
    # Archived rows already passed their source checks. These generated ticks
    # have a dummy Pod name, unrelated to the source in the archived body.
    targets, table = repair._table(rows, args, window, initial, synthetic_pod=True)
    require(targets == {i for i, (t, line) in enumerate(timed) if start <= t <= end and audit._target(line)})
    for mask in range(16):
        allowed = not (
            (mask & 1 and include == PATTERN)
            or (mask & 2 and not exclude)
            or (mask & 4 and end % 1000 == 0)
            or (mask & 8 and (not limit or limit >= 120))
        )
        require((mask in table) == allowed)
        if allowed:
            _, (selected, *_) = _actual(api, rows, start, end, include, exclude, limit, mask)
            require(table[mask] == [ids[id(r)] for r in selected])
    return repair._summary(targets, table), len(table)


def event(status=302, method="POST"):
    return json.dumps(
        {
            "http.req.method": method,
            "http.req.path": "/cart",
            "message": "request complete",
            "http.req.id": "example",
            "http.resp.status": status,
            "http.resp.took_ms": 2,
        }
    )


def controls(api):
    failure = event(500)
    target = event()
    read = event(method="GET")
    cases = [
        ([(650, failure), (800, target)], "POST /cart", "POST", 1, ["fields+clear+outward+limit120"]),
        ([(510, target), (720, read)], "/cart", None, 1, ["fields+outward", "outward+limit120"]),
        ([(501, read)], "/cart", None, 1, []),
        ([(501, target)] * 121, PATTERN, None, 20, []),
        ([(501, target), (900, failure)], "/cart", None, 1, ["outward+limit120"]),
    ]
    checked = 0
    for rows, include, exclude, limit, expected in cases:
        info, n = verify(api, rows, 500, 830, include, exclude, limit)
        checked += n
        require(["+".join(s["changes"]) for s in info["plans"]] == expected)
    require(
        verify(api, [(504, target), (505, read)], 0, 1000, "/cart", None, 1)[0]["plans"][0]["changes"]
        == ["fields"]
    )
    return checked


def run(root):
    api = pinned._load(root)
    stats = Counter()
    results = {}
    matrix = [
        ("broad", "/cart", None),
        ("literal", "POST /cart", None),
        ("exclude", "/cart", "POST"),
        ("fields", PATTERN, None),
    ]
    controls(api)
    for _, lines in audit.pages(stats):
        stats["pages"] += 1
        # Use artificial ordered ticks, never interpret unknown container clocks.
        timed = list(enumerate(lines, 1))
        end = 1000 * (1 + len(timed) // 1000)
        for name, inc, exc in matrix:
            info, n = verify(api, timed, 0, end, inc, exc, 20)
            stats["selections"] += n
            counts = results.setdefault(name, Counter())
            counts[info["state"]] += 1
            if info["plans"]:
                shortest = min(len(p["changes"]) for p in info["plans"])
                counts[f"needs_{shortest}"] += 1
                counts["alternatives"] += int(len(info["plans"]) > 1)
    require((stats["runs"], stats["all_logs"], stats["pages"]) == (24, 546, 104))
    return {"stats": dict(stats), "results": results}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", required=True, type=Path)
    print(json.dumps(run(parser.parse_args().source), sort_keys=True))
