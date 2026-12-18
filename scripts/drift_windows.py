"""Compare requested versus executable windows without running any archived query."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import (
    dispatch_comparison,
    drift_positions,
    drift_window_controls,
    log_retry_review,
    redecision,
)
from triage import (
    decision_drift,
    decision_windows,
    dispatch_review,
    log_precision,
    log_retry,
    log_window,
)
from triage import log_window_preflight as pre
from triage.redecision import require


def _drafts(history, executors):
    """Compute each forecast before the response in its own batch."""
    counts = Counter()
    params, events = {}, {}
    for i, message in enumerate(history):
        if message["role"] != "assistant":
            continue
        prefix = history[: i + 1]
        turn, issued = dispatch_review._inventory(prefix)
        counts["turns"] += 1
        require(turn == counts["turns"])
        drafts = [(issued[r["id"]], r) for r in message.get("tool_calls") or ()]
        forecast, tails = decision_windows.partition(decision_windows.checks(turn, drafts))
        expected_tails = []
        counts["calls"] += len(drafts)
        for number, req in drafts:
            if req["function"]["name"] != log_retry.TOOL:
                continue
            counts["logs"] += 1
            p = decision_windows.parameters(req)
            window = decision_windows.compare(p)
            if not window:
                continue
            params[number] = p
            counts["eligible"] += 1
            if executors:
                for mode in pre.MODES:
                    guess = pre.predict(p, mode=mode)
                    drift_window_controls.verify_clock(
                        executors[mode], guess, start=p["start_time"], end=p["end_time"]
                    )
                    counts["boundaries_checked"] += 1
            counts["changed"] += int(window.effective != window.requested)
            start, end = window.requested
            tail = end % 1000
            if tail and end - tail >= start:
                expected_tails.append({"turn": turn, "issued": number, **window.offsets(), "tail_ms": tail})
            if window.effective[0] != window.effective[1]:
                continue
            counts["same_second"] += 1
            counts["disjoint"] += int(window.disjoint)
            events[number] = {"turn": turn, "issued": number, "disjoint": window.disjoint, **window.offsets()}
        require(tails == expected_tails)
        counts["tail_calls"] += len(tails)
        counts["tail_turns"] += int(bool(tails))
        require(
            forecast
            == [
                {k: v for k, v in events[n].items() if k != "disjoint"}
                for n, _ in drafts
                if n in events and events[n]["disjoint"]
            ]
        )
    return counts, params, events


def _retries(history, indices, params, counts):
    """Last unambiguous prior empty page and an otherwise unchanged, strictly wider retry."""
    steps, _ = log_retry_review._freeze(history, indices)
    require(steps == log_retry.scan(history, indices)["decisions"])
    out = []
    for step in steps:
        if step["state"] != "compare":
            continue
        counts["comparisons"] += 1
        counts["unknown_clock"] += int(step["clock"] == "unknown")
        old, now = step["prior"][0], step["call"]
        if old not in params or now not in params:
            continue
        counts["both_eligible"] += 1
        change = pre.expansion(params[old], params[now], mode=pre.UPSTREAM)
        if change is None:
            continue
        require(pre.expansion(params[old], params[now], mode=log_precision.MODE) == "expanded")
        counts["strict_expansion"] += 1
        counts["no_effect"] += int(change == "unchanged")
        out.append(
            {
                "prior": old,
                "visible_from": step["visible_from"],
                "turn": step["turn"],
                "issued": now,
                "stage": step["stage"],
                "upstream": change,
                "previous_clock": step["clock"],
            }
        )
    return out


def audit(history, archive, *, executors=None):
    decision_drift._prefix(history, False)
    require(not history[-1].get("tool_calls"))
    counts, params, events = _drafts(history, executors)
    _, indices = dispatch_review._inventory(history)
    retries = _retries(history, indices, params, counts)

    # Bind independent later evidence only after the above predictions are fixed.
    raw = {"messages": history, "tool_calls": archive, "result": history[-1]["content"]}
    slots, _ = drift_positions.positions(history, archive)
    order, _ = dispatch_comparison._freeze(history, static_checks=True)
    require([indices[key] for key, _, _ in order] == list(range(1, len(slots) + 1)))
    by_archive = {n: i for i, n in enumerate(slots, 1)}
    dispatch_comparison._check_originals(
        raw, history, {key: slots[n - 1] for key, n in indices.items()}, order, sorted(params)
    )
    observations = {o["call"]: o for o in log_retry.scan(history, indices)["observations"]}
    baseline = log_window.audit(raw)
    require(baseline["state"] == "ok")
    counts["baseline_same_second"] = baseline["counts"].get("same_second_empty", 0)
    for n, row in events.items():
        seen = observations[n]
        require(seen["visible_from"] > row["turn"])
        row["archive"] = slots[n - 1]
        row["reply"] = {"visible_from": seen["visible_from"], "kind": seen["kind"]}
        if seen["kind"] == "empty":
            row["reply"].update(stage=seen["stage"], after_text=seen["matched"] - seen["excluded"])
            counts["time_empty"] += int(seen["stage"] == "time")
    for finding in baseline["findings"]:
        if finding["code"] not in ("same_second_empty", "wider_window_control"):
            continue
        n = by_archive[finding["calls"][0]]
        if n not in events:
            counts["baseline_uncovered_" + finding["code"]] += 1
            continue
        if finding["code"] == "same_second_empty":
            events[n]["old_visible"] = finding["visible_from"]
            require(events[n]["old_visible"] == events[n]["reply"]["visible_from"])
        else:
            later = by_archive[finding["calls"][1]]
            require(later in params and pre.expansion(params[n], params[later], mode=pre.UPSTREAM))
            events[n]["later_rows"] = {
                "issued": later,
                "archive": slots[later - 1],
                "turn": order[later - 1][1],
                "visible_from": finding["visible_from"],
                **finding["evidence"],
            }
    for entry in retries:
        current, prior = entry["issued"], entry["prior"]
        entry.update(
            archive=slots[current - 1],
            prior_archive=slots[prior - 1],
            later_status=archive[slots[current - 1] - 1]["result"]["status"],
        )
    rows = {"same_second": list(events.values()), "expansions": retries}
    _, tails = decision_windows.partition(decision_windows.timeline(history))
    require(len(tails) == counts["tail_calls"])
    for row in tails:
        n = row["issued"]
        row["archive"] = slots[n - 1]
        if page := row.get("page"):
            require(page["visible_from"] == observations[n]["visible_from"] > row["turn"])
            counts["tail_nonempty" if page["shown"] else "tail_empty"] += 1
            counts["tail_limited"] += int(page["shown"] < page.get("available", 0))
        else:
            counts["tail_unverified"] += 1
    if tails:
        rows["tail"] = tails
    return counts, rows


def collect(source=None):
    executors = drift_window_controls.executors(source) if source else None
    counts, by_run = Counter(), {}
    for label, history, archive in redecision.histories():
        c, rows = audit(history, archive, executors=executors)
        counts.update(c)
        counts["runs"] += 1
        counts["disjoint_runs"] += int(c["disjoint"] > 0)
        counts["tail_runs"] += int(c["tail_calls"] > 0)
        if any(rows.values()):
            by_run[label] = rows
    return {"counts": dict(counts), "calls_by_run": by_run, "model": log_precision.SHA}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, help="Verify both modes locally on empty synthetic inputs")
    args = parser.parse_args()
    try:
        print(json.dumps(collect(args.source), sort_keys=True, allow_nan=False))
    except Exception:  # noqa: BLE001 - never include request fields in terminal errors
        raise SystemExit("Window comparison could not be verified.") from None
