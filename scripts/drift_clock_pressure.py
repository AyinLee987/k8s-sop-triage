"""Probe display pressure after widening a log window, using synthetic row identities only."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import drift_clock_authors as authors
from triage import decision_log_time, log_precision, log_window_preflight
from triage.redecision import require


def _run(api, task, params, rows):
    logs = [
        api.StructuredLog(timestamp_ms=ms, container="app", content=f"{task.word} {key}") for ms, key in rows
    ]
    results, available, *_ = api.filter_logs(logs, api.FetchPodLogsParams(**params))
    return available, [int(row.content.split()[1]) for row in results]


def observe(task, request, mode, burst, api=None):
    require(type(burst) is int and 0 <= burst <= 50)
    p = decision_log_time._expanded(request)
    facts = authors.observe(task, request, mode)
    require(facts["advertised_ok"])
    left, right = log_window_preflight.predict(p, mode=mode).effective
    a, b = task.bounds()
    times = [a, a + 1, (a + b) // 2, b - 1, b] + [b + 1] * burst
    # Stable order for distinct event ids sharing a millisecond, like a same-tick burst.
    rows = list(zip(times, range(len(times)), strict=True))
    matching = [key for ms, key in rows if left <= ms <= right]
    selected = matching[-p["limit"] :]
    if api is not None:
        available, returned = _run(api, task, p, rows)
        require(available == len(matching) and returned == selected)
    inside = [i for i in selected if i < 5]
    lost = [i for i in matching if i < 5 and i not in inside]
    return {
        "target": inside,
        "outside": len(selected) - len(inside),
        "evicted": lost,
        "missed_by_clock": [i for i in range(5) if i not in matching],
    }


def collect(source=None):
    apis = {}
    if source is not None:
        from scripts.drift_window_controls import executors

        apis = executors(source)
    old, new = log_window_preflight.UPSTREAM, log_precision.MODE
    counts = {}
    for burst in (0, 45, 46, 50):
        totals = {}
        batches = zip(
            authors.TASKS, authors.fixture("drafts"), authors.fixture("preview_review"), strict=True
        )
        for tasks, drafts, review in batches:
            for task, draft, revised in zip(tasks, drafts, authors.revise(drafts, review), strict=True):
                for tag, request, mode in (
                    ("draft", draft, old),
                    ("preview", revised, old),
                    ("fixed", draft, new),
                ):
                    result = observe(task, request, mode, burst, apis.get(mode))
                    kept = len(result["target"])
                    totals.setdefault(tag, Counter()).update(
                        requests=1,
                        complete=int(kept == 5),
                        target=kept,
                        outside=result["outside"],
                        evicted=len(result["evicted"]),
                        clock=len(result["missed_by_clock"]),
                        only_outside=int(not kept and bool(result["outside"])),
                    )
        counts[str(burst)] = totals
    return {"executor_verified": bool(apis), "counts": counts}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path)
    print(json.dumps(collect(parser.parse_args().source), sort_keys=True, allow_nan=False))
