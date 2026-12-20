"""Cost of one notice with and without rechecking old decisions. Pinned local replay only."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from contextlib import ExitStack
from pathlib import Path
from time import perf_counter_ns
from unittest.mock import patch

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import redecision
from triage import decision_drift, decision_review, drift_first_notice
from triage.redecision import require


def boundaries(history):
    for i, m in enumerate(history):
        if m["role"] == "assistant" or (
            m["role"] == "tool" and (i + 1 == len(history) or history[i + 1]["role"] != "tool")
        ):
            yield i + 1


def _count(fn, stats, key):
    def observed(messages, *args, **kwargs):
        stats[key] += 1
        stats[key + "_messages"] += len(messages)
        return fn(messages, *args, **kwargs)

    return observed


def _counters():
    return Counter(pending=0, issues=0, pending_messages=0, issues_messages=0)


def _timing(times):
    ordered = sorted(times)
    return {
        "total_ms": round(sum(times) / 1e6, 2),
        "p95_ms": round(ordered[(95 * len(times) - 1) // 100] / 1e6, 3),
    }


def _pass(histories, mode, *, timing):
    """Profile calls separately from timing. The same visits give a stop-at-first subset."""
    all_counts, stop_counts, quiet_counts = _counters(), _counters(), _counters()
    all_times, stop_times, quiet_times = [], [], []
    results = []
    with ExitStack() as stack:
        if not timing:
            for module, name, key in (
                (decision_drift, "pending", "pending"),
                (decision_review, "_issues", "issues"),
            ):
                stack.enter_context(
                    patch.object(module, name, _count(getattr(module, name), all_counts, key))
                )
        for history in histories:
            reader = drift_first_notice.Cursor().review if mode == "cursor" else drift_first_notice.review
            prior = None
            episode = []
            start_counts = all_counts.copy()
            start_time = len(all_times)
            for end in boundaries(history):
                prefix = history[:end]
                start = perf_counter_ns() if timing else 0
                result = reader(prefix, compacted=False)
                if timing:
                    all_times.append(perf_counter_ns() - start)
                all_counts["boundaries"] += 1
                if prior:
                    require(result == {**prior, "state": "prior"})
                elif result["state"] == "first":
                    prior = result
                    stop_counts.update(all_counts - start_counts)
                    stop_times.extend(all_times[start_time:])
                else:
                    require(result == {"state": "quiet"})
                episode.append(result)
            if prior is None:
                for counts, times in ((stop_counts, stop_times), (quiet_counts, quiet_times)):
                    counts.update(all_counts - start_counts)
                    times.extend(all_times[start_time:])
            results.append(episode)
    report = {}
    for name, counts, times in (
        ("all", all_counts, all_times),
        ("until_first", stop_counts, stop_times),
        ("quiet_runs", quiet_counts, quiet_times),
    ):
        if timing:
            if times:
                report[name] = _timing(times)
        else:
            report[name] = dict(counts)
    return results, report


def run(*, timing=False):
    histories = [h for _, h, _ in redecision.histories()]
    require(len(histories) == 24)
    modes = ("stateless", "cursor")
    reference = None
    reports = {}
    if timing:
        for mode in modes:
            _pass(histories[:1], mode, timing=True)
    for mode in modes + modes[::-1] if timing else modes:
        results, report = _pass(histories, mode, timing=timing)
        if reference is None:
            reference = results
        require(results == reference)
        reports.setdefault(mode, []).append(report)
    states = Counter(x["state"] for episode in reference for x in episode)
    require(states == {"first": 18, "prior": 484, "quiet": 424})
    return {"runs": len(histories), "states": states, "timed": timing, "reports": reports}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--timing", action="store_true")
    args = cli.parse_args()
    try:
        print(json.dumps(run(timing=args.timing), sort_keys=True))
    except Exception:  # noqa: BLE001 - suppress private data
        raise SystemExit("Could not verify notice replay.") from None
