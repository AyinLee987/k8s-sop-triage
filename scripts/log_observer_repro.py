"""Check concurrent, invocation-local observations against synthetic pinned Holmes calls."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import log_filter_choice as choices
from scripts import log_stages_repro as stages
from scripts import log_window_repro as pinned
from triage import log_observer


def _require(ok):
    if not ok:
        raise ValueError("unexpected concurrent observation")


def _params(api, case, start=0, end=1000):
    return api.FetchPodLogsParams(
        namespace="boutique",
        pod_name=stages.POD,
        start_time=pinned._at(start) if case.window else None,
        end_time=pinned._at(end) if case.window else None,
        filter=case.include,
        exclude_filter=case.exclude,
        limit=case.limit,
    )


def _run(api, params, current, previous_case, *, observed, barrier=None):
    branches = []

    def read(request, previous=False):
        _require(request is params)
        branches.append(previous)
        if not previous and barrier is not None:
            barrier.wait()
        source = previous_case if previous else current
        if source is None:
            return api.LogResult(logs=[], error="unavailable", return_code=1, has_multiple_containers=False)
        result = api._parse_kubectl_logs(None, stages._input(source))
        result.return_code = 0
        return result

    tool = SimpleNamespace(_fetch_kubectl_logs=read)
    if observed:
        response, note = log_observer.profile(api.fetch_pod_logs, tool, params)
    else:
        response, note = api.fetch_pod_logs(tool, params), None
    _require(sorted(branches) == [False, True])
    return vars(response), note


def _pair(api, current, previous, params, *, barrier=None):
    original, _ = _run(api, params, current, previous, observed=False)
    annotated, note = _run(api, params, current, previous, observed=True, barrier=barrier)
    _require(original == annotated)
    if note:
        text = json.dumps(note) + log_observer.describe(note)
        _require(
            not any(s in text for s in ("frontend", "boutique", "error", "retry", "unavailable", "occurrence"))
        )
    return original, note


def reproduce(source):
    api = pinned._load(source)
    env = api.add_metadata.__globals__
    # Only this isolated, hash-verified module has a frozen metadata clock.
    env["datetime"] = stages._Clock
    snapshot = env.copy()
    empty = stages.Case(())
    batch = list(choices.examples())
    overlap = Barrier(len(batch), timeout=15)

    def compare(index_item):
        i, (expected, case) = index_item
        # Different windows make borrowing another request's bounds detectable.
        shift = i * 5000
        shifted = tuple((stamp + shift if stamp is not None else None, msg) for stamp, msg in case.rows)
        response, note = _pair(
            api,
            replace(case, rows=shifted[:2]),
            replace(case, rows=shifted[2:]),
            _params(api, case, shift, shift + 1000),
            barrier=overlap,
        )
        _require(response["status"] == "no_data" and note and note["check"] == expected)
        _require(note["current"] == note["previous"] == "read" and note["total"] == 4)
        _require(note["current_rows"] == note["previous_rows"] == 2)
        return note

    with ThreadPoolExecutor(max_workers=len(batch)) as executor:
        concurrent = list(executor.map(compare, enumerate(batch)))
    _require(env == snapshot and not overlap.broken)
    case = batch[0][1]
    cases = (
        ("current", case, empty, "include", "no_data"),
        ("previous", empty, case, "include", "no_data"),
        ("previous_failed", case, None, "include", "no_data"),
        ("current_failed", None, case, "source", "no_data"),
        ("no_rows", empty, empty, "source", "no_data"),
        ("empty_previous_only", None, empty, "source", "no_data"),
        ("empty_current_only", empty, None, "source", "no_data"),
        ("both_failed", None, None, None, "error"),
        ("nonempty", stages.Case(((250, "error"),)), empty, None, "success"),
    )
    pages = []
    results = {}
    for label, now, old, expected, status in cases:
        response, note = _pair(api, now, old, _params(api, case))
        _require(response["status"] == status and (note and note["check"]) == expected)
        if note:
            _require(note["current"] == ("failed" if now is None else "read"))
            _require(note["previous"] == ("failed" if old is None else "read"))
            if now is None:
                _require("groups" not in note and "当前容器" in log_observer.describe(note))
            elif old is None:
                _require("上一个容器" in log_observer.describe(note))
        if len(pages) < 4:
            pages.append(response)
        results[label] = {"status": status, "code": response["return_code"], "note": note}
    _require(len(pages) == 4 and all(r == pages[0] for r in pages))
    _require(pages[0]["return_code"] == 0 and env == snapshot)
    _require(results["current"]["note"]["current_rows"] == results["previous"]["note"]["previous_rows"] == 4)
    _require(len({log_observer.describe(r["note"]) for r in list(results.values())[:4]}) == 4)
    pairs = len(results) + len(concurrent)
    return {
        "sha": pinned.SHA,
        "synthetic": True,
        "summary": {
            "pairs": pairs,
            "observed_reads": 2 * pairs,
            "plain_reads": 2 * pairs,
            "simultaneous": len(concurrent),
            "same_visible_page": len(pages),
            "statuses": dict(Counter(r["status"] for r in results.values()) + Counter(no_data=len(concurrent))),
        },
        "concurrent": concurrent,
        "sources": results,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    report = reproduce(args.source)
    print(json.dumps(report if args.json else report["summary"], indent=2))


if __name__ == "__main__":
    main()
