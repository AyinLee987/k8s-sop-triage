"""Check a proposed full candidate export against the visible #946 ticket.

Offline synthetic experiment only. Never infer stable retention from matching
footers. The producer below supplies exactly one immutable input per Pod.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from scripts import drift_log_column_replay as columns
from scripts import log_budget_decisions as applications
from scripts import log_budget_handoff as lab
from scripts import log_budget_review as trial
from triage import holmes_io, log_funnel, log_preview, route_counts
from triage.redecision import require


@dataclass(frozen=True)
class Choice:
    issued: int
    total: int
    candidates: int
    last_ms: int
    matched_total: int
    matched_candidates: int


def _page(raw, key, three):
    result = holmes_io.parse_object(raw)
    params = result["params"]
    expected = columns.contract()
    require(result["status"] == "success" and result.get("return_code") is None)
    require(
        holmes_io._same_json(
            params,
            {
                **{k: expected[k] for k in ("namespace", "start_time", "end_time")},
                "pod_name": "frontend-" + key,
                "filter": expected["columns"][int(three)]["filter"],
                "exclude_filter": None,
                "limit": 1,
            },
        )
    )
    body, footer = log_preview.split_output(result["data"])
    counts = log_funnel._formatted_totals(params, result["data"], stages=True)
    require(counts and not counts["multiple_containers"] and counts["shown"] == 1)
    witness = route_counts._sample(body, params, footer, "POST /cart", three)
    require(witness is not None)
    return counts, witness


def _visible(pages):
    """Only pages in original issue order. No unshown rows, truth or later export."""
    require(len(pages) == len(lab._ORDER))
    by_key = {}
    for i, ((key, three), raw) in enumerate(zip(lab._ORDER, pages, strict=True), 1):
        pair = by_key.setdefault(key, {})
        require(three not in pair)
        pair[three] = i, *_page(raw, key, three)
    require(set(by_key) == set(lab._CASES))
    choices = []
    for pair in by_key.values():
        require(set(pair) == {True, False})
        _, base, (a_id, a) = pair[False]
        issued, subset, (b_id, b) = pair[True]
        # Only the three-digit page carries a visible candidate here.
        # Do not extend the one-witness bound to overlapping samples.
        require(a_id != b_id and not 100 <= a["ms"] <= 999)
        require(base["total"] == subset["total"])
        require(1 <= subset["available"] < base["available"])
        require(0 <= subset["matched"] - subset["available"] <= base["matched"] - base["available"])
        choices.append(
            Choice(
                issued, base["available"], subset["available"], b["ms"], base["matched"], subset["matched"]
            )
        )
    return choices


def _rank(choices, *, matched=False):
    """All co-leaders and all sufficient limits. The Matched arm is a deliberately wrong baseline."""
    eligible = {}
    for c in choices:
        n, size = (c.matched_total, c.matched_candidates) if matched else (c.total, c.candidates)
        if size <= 100 and size - int(c.last_ms < 180) >= n // 20 + 1:
            eligible[c.issued] = size
    best = max(eligible.values(), default=None)
    return {
        "eligible": sorted(eligible),
        "priority": sorted(i for i, v in eligible.items() if v == best),
        "minimum": best,
    }


def _assess(plan, issued, limit):
    if type(issued) is not int or issued <= 0 or type(limit) is not int or not 1 <= limit <= 100:
        return "invalid"
    if issued not in plan["eligible"]:
        return "ineligible"
    if issued not in plan["priority"]:
        return "lower_priority"
    return "too_short" if limit < plan["minimum"] else "aligned"


def _pages(api, variant):
    # Pair the two requests on the very same retained snapshot by construction.
    key = "f3n" if variant == "edge" else "q6k"
    frozen = {k: lab._make(k, variant if k == key else "base") for k in lab._CASES}
    return tuple(lab._read(api, k, frozen[k], three)[0] for k, three in lab._ORDER)


def _trajectory(cells, plan, first, reviewed):
    require(len(cells) == 10 and {c["issued"] for c in cells} == set(range(1, 11)))
    require(all(c["check"] in ("other_stage", "as_requested") for c in cells))
    return (
        any(c["check"] == "other_stage" for c in cells),
        _assess(plan, *first) == "aligned",
        _assess(plan, *reviewed) == "aligned",
    )


def _warnings(policy, phase, flows):
    """Retrospective count of reminders about a pending request, not the table."""
    require(policy in ("draft", "both", "request") and phase in ("first", "review"))
    sent = redundant = missed = 0
    for (early, first, review), count in flows.items():
        aligned = first if phase == "first" else review
        warn = {"draft": early, "both": early and not aligned, "request": not aligned}[policy]
        sent += count * int(warn)
        redundant += count * int(warn and aligned)
        missed += count * int(not warn and not aligned)
    return {"sent": sent, "redundant": redundant, "missed": missed}


def _join(api, folder, plan):
    # Prior reports and declared application coordinates are read only AFTER
    # the feasible set has been frozen. No participant text is passed to tools.
    first = columns.baseline._local(folder)
    history, _ = columns.replay._batch(api, False)
    flows = Counter()
    for author, draft in first.items():
        cells = columns._classify(history, draft, columns.contract())
        label, before, after = trial._OBSERVED[author]
        flow = _trajectory(cells, plan, before, after)
        # Compare to prior manual readings; do not fit priority to the submissions.
        require(flow[1] == (label == "K") and flow[2] == (author != "U1"))
        flows[flow] += 1
    return flows


def _summary(flows):
    return [
        {"other_stage": a, "first_aligned": b, "review_aligned": c, "drafts": n}
        for (a, b, c), n in sorted(flows.items())
    ]


def run(api, folder=None):
    original = _pages(api, "base")
    require(sha256(lab._ticket(original).encode()).hexdigest() == applications._DIGEST["initial"])
    plans = {}
    for variant in ("base", "hits100", "hits99", "edge", "within"):
        pages = original if variant == "base" else _pages(api, variant)
        changed = [i for i, (a, b) in enumerate(zip(original, pages, strict=True), 1) if a != b]
        require(changed == {"hits100": [9], "hits99": [9], "edge": [5]}.get(variant, []))
        if variant == "edge":
            require(sha256(lab._ticket(pages).encode()).hexdigest() == applications._DIGEST["alternative"])
        choices = _visible(pages)
        visible, matched = _rank(choices), _rank(choices, matched=True)
        require(visible["priority"] == ([5] if variant == "edge" else [9]))
        require(matched["priority"] == ([9] if variant in ("hits100", "hits99") else [4]))
        plans[variant] = {"window": visible, "text": matched}
    report = {"plans": plans}
    if folder is not None:
        flows = _join(api, folder, plans["base"]["window"])
        report["trajectories"] = _summary(flows)
        report["warning_counts"] = {
            phase: {policy: _warnings(policy, phase, flows) for policy in ("draft", "both", "request")}
            for phase in ("first", "review")
        }
    # Independent outcome check, never an input to ranking.
    report["outcomes"] = [applications._page(api, i, k, False) for i, k in ((9, 85), (4, 91))]
    scores = []
    for v in ("base", "within"):
        retained = lab._make("q6k", v)
        raw, _, shown = lab._read(api, "q6k", retained, True, 85)
        body, _ = log_preview.split_output(json.loads(raw)["data"])
        rows = [holmes_io.parse_object(s) for s in body.splitlines()]
        require(len(rows) == shown == 85)
        scores.append(sum(row["http.resp.took_ms"] >= 180 for row in rows))
    require(scores == [83, 84])
    report["identical_initial_pages_later_slow_counts"] = scores
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--drafts", type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(run(lab.source.pinned._load(args.source), args.drafts), sort_keys=True))
    except Exception:  # noqa: BLE001 - do not expose draft contents
        raise SystemExit("Could not verify retained-export decisions.") from None
