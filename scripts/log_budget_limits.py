"""What can an author know before the single retained-log export?

These are synthetic fixed inputs. The original priority stays mandatory.
The number of possible misses is a sensitivity measure, not a probability.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from hashlib import sha256
from itertools import product
from pathlib import Path
from types import SimpleNamespace

from scripts import log_budget_handoff as lab
from scripts import log_budget_preflight as preflight
from triage import log_preview, remediate, route_snapshot
from triage.kube import KubeResult
from triage.redecision import require

_COORDS = ((4, 91), (9, 85))


def _r2x(low):
    """Move 28 or 29 originally hidden candidates below threshold, leaving the last intact."""
    original = lab._make("r2x")
    require(original.requests[0].ms == 180)
    rows = []
    for i, r in enumerate(original.requests):
        if 1 <= i <= 28 or (low and i == 0):
            require(180 <= r.ms <= 999)
            row = json.loads(r.text)
            row["http.resp.took_ms"] = 179
            text = json.dumps(row, sort_keys=True, separators=(",", ":"))
        else:
            text = r.text
        rows.append((r.at, text))
    rows.append((780000, lab.source._OTHER))
    return lab.source._snapshot(rows, pod="frontend-r2x", total=len(rows))


def replicas(*, low, within):
    """A uses (False,False) and B uses (True,True). The other two are boundary controls."""
    return {
        key: _r2x(low) if key == "r2x" else lab._make(key, "within" if within and key == "q6k" else "base")
        for key in lab._CASES
    }


def _screen(choices):
    rule = preflight._rank(choices)
    eligible = {}
    for row in choices:
        if row.issued not in rule["eligible"]:
            continue
        need = row.total // 20 + 1
        missing = max(0, need - int(row.last_ms >= 180))
        unseen = row.candidates - 1
        require(0 <= missing <= unseen)
        eligible[row.issued] = {
            "needed": need,
            "unseen": unseen,
            "need_from_unseen": missing,
            "may_miss": unseen - missing,
        }
    best = max((v["may_miss"] for v in eligible.values()), default=None)
    return {
        "details": eligible,
        "priority": rule["priority"],
        "most_misses_allowed": sorted(k for k, v in eligible.items() if v["may_miss"] == best),
    }


def _window(snapshot):
    return [r for r in snapshot.requests if 0 <= r.at <= lab.source._END]


def _monitor(snapshots):
    # Same exact set of in-window completions supplied to the real observation
    # callback. This is stronger than knowing that two live reads had equal sizes.
    events = sorted((r for s in snapshots.values() for r in _window(s)), key=lambda r: r.at)
    payload = "\n".join(r.text for r in events)
    received = []
    stats = remediate.observe(
        SimpleNamespace(_run=lambda *args: KubeResult(True, payload)),
        "2025-01-01T00:00:00Z",
        min_seconds=0,
        max_seconds=0,
        on_sample=lambda *args: received.append(route_snapshot.capture(*args)),
    )
    (routes,) = received
    require(
        routes and stats["requests"] == len(events) and routes["routes"]["POST /cart"]["n"] == len(events)
    )
    return stats, routes


def _outcome(api, original, snapshots, n, limit):
    require((n, limit) in _COORDS)
    key, three = lab._ORDER[n - 1]
    require(three)
    snap = snapshots[key]
    raw, (_, available), shown = lab._read(api, key, snap, True, limit)
    page = json.loads(raw)
    require(page["params"] == dict(json.loads(original[n - 1])["params"], limit=limit))
    body, _ = log_preview.split_output(page["data"])
    rows = [json.loads(line) for line in body.splitlines()]
    total, count, _, expected, _ = lab._counts(snap)
    require(shown == available == count == len(rows) == len({r["http.req.id"] for r in rows}))
    actual = sum(r["http.resp.took_ms"] >= 180 for r in rows)
    require(actual == expected)
    return {"rows": shown, "slow": actual, "proves": actual * 20 > total}


def _scores(answers, plan):
    out = {}
    for idx, stage in ((1, "before"), (2, "after")):
        choices = [v[idx] for v in preflight.trial._OBSERVED.values()]
        require(set(choices) == set(_COORDS))
        out[stage] = {
            "aligned": sum(i in plan["priority"] for i, _ in choices),
            "proves": sum(answers[i]["proves"] for i, _ in choices),
            "limits": sum(n for _, n in choices),
            "shown": sum(answers[i]["rows"] for i, _ in choices),
        }
    return out


def run(api):
    original = preflight._pages(api, "base")
    require(sha256(lab._ticket(original).encode()).hexdigest() == preflight.applications._DIGEST["initial"])
    first = preflight._visible(original)
    plan = _screen(first)
    require(plan["priority"] == [9] and plan["most_misses_allowed"] == [4])
    changed = preflight._visible(preflight._pages(api, "hits100"))
    require(_screen(changed) == plan)
    require([preflight._rank(c, matched=True)["priority"] for c in (first, changed)] == [[4], [9]])
    result = {}
    pooled = None
    for low, within in product((False, True), repeat=2):
        snapshots = replicas(low=low, within=within)
        pages = tuple(lab._read(api, key, snapshots[key], three)[0] for key, three in lab._ORDER)
        require(pages == original)
        if low == within:
            combined = _monitor(snapshots)
            histogram = Counter(r.ms for s in snapshots.values() for r in _window(s))
            if not low:
                pooled = combined, histogram
            else:
                require(pooled == (combined, histogram))
        outcomes = {i: _outcome(api, pages, snapshots, i, limit) for i, limit in _COORDS}
        require(outcomes[4]["slow"] == 51 - int(low) and outcomes[9]["slow"] == 83 + int(within))
        label = ("B" if low else "A") if low == within else ("both" if within else "neither")
        result[label] = {"exports": outcomes, "applications": _scores(outcomes, plan)}
    return {
        "screen": plan,
        "same_initial_replies": len(original),
        "pooled_A_B": pooled[0][1]["routes"]["POST /cart"],
        "cases": result,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    print(json.dumps(run(lab.source.pinned._load(parser.parse_args().source)), sort_keys=True))
