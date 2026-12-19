"""Separate the evaluation instant from stream clocks on a closed synthetic case.

The ID cross-check is only for the bounded test source. Never use it as an
alert expression, index or full-log query on real traffic.
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from scripts import log_budget_limits as bounds
from triage import log_preview
from triage.redecision import require

from . import pod_slow
from . import pod_slow_cart as cart
from . import pod_slow_repro as native
from .local_loki import VERSION, local_loki

_DELAY = 1_100_000_000


def _members(server, stamp):
    # Exactly 454 synthetic candidates. This test cannot be reused for the
    # 8184-entry denominator, which exceeds the default limit of 500 series.
    template = pod_slow.expressions("cart")["three"]
    require(template.count("sum by (pod)") == template.count("| keep pod ") == 1)
    query = template.replace("sum by (pod)", "sum by (pod,http_req_id)").replace(
        "| keep pod ", "| keep pod,http_req_id "
    )
    result = {}
    for item in server.vector(query, stamp):
        labels = item["metric"]
        require(set(labels) == {"pod", "http_req_id"} and item["value"][1] == "1")
        pod, rid = labels["pod"], labels["http_req_id"]
        require(pod in {"frontend-" + k for k in cart.lab._CASES} and rid.startswith("synthetic-"))
        ids = result.setdefault(pod, set())
        require(rid not in ids)
        ids.add(rid)
    require(sum(map(len, result.values())) == 454)
    return result


def _window(data, delta_ns):
    lower = delta_ns
    upper = cart.lab.source._END * 10**6 + delta_ns
    return {
        "frontend-" + k: [r for r in s.requests if lower < r.at * 10**6 <= upper] for k, s in data.items()
    }


def _expected(window):
    return {
        pod: {json.loads(r.text)["http.req.id"] for r in rows if 100 <= r.ms <= 999}
        for pod, rows in window.items()
    }


def _check_counts(pods, window):
    require(pods.keys() == window.keys())
    for pod, rows in window.items():
        values = [r.ms for r in rows]
        n = len(values)
        slow = sum(v >= 180 for v in values)
        hits = sum(180 <= v <= 999 for v in values)
        require(
            pods[pod]
            == {
                "total": n,
                "slow": slow,
                "three": sum(100 <= v <= 999 for v in values),
                "three_slow": hits,
                "over_five_percent": 20 * slow > n,
                "three_over_five_percent": 20 * hits > n,
            }
        )


def _exports(api, data):
    results = {}
    for n, limit in bounds._COORDS:
        key, three = cart.lab._ORDER[n - 1]
        require(three)
        page, (_, count), shown = cart.lab._read(api, key, data[key], True, limit)
        body, _ = log_preview.split_output(json.loads(page)["data"])
        ids = {json.loads(line)["http.req.id"] for line in body.splitlines()}
        require(shown == count == len(ids))
        results["frontend-" + key] = ids
    require(set(results) == {"frontend-r2x", "frontend-q6k"})
    return results


def _observe(server, stamp, data, offset):
    view = native._read(server, stamp, "cart")
    members = _members(server, stamp)
    window = _window(data, offset)
    _check_counts(view["pods"], window)
    require(view["unassigned"] is None and members == _expected(window))
    require({p: len(v) for p, v in members.items()} == {p: r["three"] for p, r in view["pods"].items()})
    return view["pods"], members


def _inject(server, stamp, data, shift):
    streams = cart._streams(data, stamp - shift)
    native._push(server, streams)
    require(
        server.query(native._RAW.replace("[12m]", "[14m]"), stamp + 70 * native.SECOND)
        == [sum(map(len, streams.values()))]
    )


def _trial(api, server, stamp, swap):
    data = cart._snapshots(swap, False)
    exports = _exports(api, data)
    _inject(server, stamp, data, 0)
    base, old = _observe(server, stamp, data, 0)
    require(all(old[k] == ids for k, ids in exports.items()))
    moved, new = _observe(server, stamp + _DELAY, data, _DELAY)
    next_stamp = stamp + 900 * native.SECOND
    _inject(server, next_stamp, data, _DELAY)
    require(_observe(server, next_stamp, data, _DELAY) == (moved, new))
    require(all(len(old[k] - new[k]) == len(new[k] - old[k]) == 1 for k in old))
    overlap = sum(len(new[k] & old[k]) for k in exports)
    changed = sorted(k for k in old if base[k] != moved[k])
    require(changed == (["frontend-r2x"] if swap else []))
    r = "frontend-r2x"
    require((base[r]["three_slow"], moved[r]["three_slow"]) == (51 - int(swap), 51))
    require(base[r]["total"] == moved[r]["total"] == 1000)
    require(base[r]["three_over_five_percent"] is (not swap) and moved[r]["three_over_five_percent"] is True)
    require(sum(map(len, exports.values())) == 164 and overlap == 162)
    return {
        "pods_with_changed_counts": len(changed),
        "matched_exports": sum(map(len, exports.values())),
        "still_in_exports": overlap,
        "all_candidates_shared": sum(len(new[p] & old[p]) for p in old),
        "r2x_over_before": base[r]["three_over_five_percent"],
        "r2x_over_after": moved[r]["three_over_five_percent"],
    }


def run(api, server):
    end = (time.time_ns() // native.SECOND - 120) * native.SECOND
    return {
        "loki": VERSION,
        "holmes": cart.lab.source.pinned.SHA,
        "A": _trial(api, server, end - 2700 * native.SECOND, False),
        "B": _trial(api, server, end - 900 * native.SECOND, True),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--loki", type=Path, required=True)
    args = parser.parse_args()
    api = cart.lab.source.pinned._load(args.source)
    with local_loki(args.loki) as server:
        print(json.dumps(run(api, server), sort_keys=True))
