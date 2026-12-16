"""Check source, precision and text advice in that order, using isolated synthetic paired fetches."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import log_observer_repro as trial
from scripts import log_stages_repro as stages
from scripts import log_window_repro as pinned
from triage import log_filter_choice, log_observer


def examples():
    for name, first in (
        ("include", ("ok",)),
        ("exclude", ("error retry",)),
        ("both", ("ok retry",)),
        ("either", ("ok", "error retry")),
    ):
        earlier = tuple((0, text) for text in first)
        yield name, stages.Case((*earlier, (581, "error")), exclude="retry", limit=1)
    yield "swap", stages.Case(((0, "error"), (581, "error")), limit=1)
    yield "outside", stages.Case(((0, "error"),), limit=1)
    yield "switched_filter", stages.Case(((0, "ok"), (581, "error retry")), exclude="retry", limit=1)
    yield "still_filtered", stages.Case(((0, "ok"), (581, "ok")), limit=1)


def _require(ok):
    if not ok:
        raise ValueError("unexpected observation precedence")


def _blind_to_precision(api, case, params):
    logs = api._parse_kubectl_logs(None, stages._input(case)).logs
    result = api.filter_logs(logs, params)
    if result[1]:
        return None
    start, end = api.process_timestamps_to_int(
        params.start_time, params.end_time, api.DEFAULT_TIME_SPAN_SECONDS
    )
    note = log_filter_choice.diagnose(logs, params.model_dump(), (start * 1000, end * 1000), result)
    _require(note)
    return note["check"]


def _review(api, case, *, current):
    params = trial._params(api, case, 500, 830)
    now, old = (case, stages.Case(())) if current else (None, case)
    original, note = trial._pair(api, now, old, params)
    _require(original["return_code"] == 0)
    if not current:
        _require(
            note["check"] == "source" and "delta" not in note and "当前容器" in log_observer.describe(note)
        )
    return original, note


def reproduce(source):
    plain = pinned._load(source)
    fixed = pinned._load(source)
    pinned.install(fixed.filter_logs.__globals__)
    pinned.check_loaded(fixed)
    for api in (plain, fixed):
        api.add_metadata.__globals__["datetime"] = stages._Clock
    reports = []
    for label, case in examples():
        prior = _blind_to_precision(plain, case, trial._params(plain, case, 500, 830))
        original, note = _review(plain, case, current=True)
        _require(
            note
            and note["check"] == "precision"
            and "groups" not in note
            and "时间精度" in log_observer.describe(note)
        )
        delta = note["delta"]
        _require(delta["collapsed"])
        failed, _ = _review(plain, case, current=False)
        _require(failed == original)
        corrected, after = _review(fixed, case, current=True)
        failed_fixed, _ = _review(fixed, case, current=False)
        _require(failed_fixed == corrected)
        if label in ("include", "exclude", "both", "either"):
            _require(prior == label and delta["effect"] == "empty_to_rows")
            _require(original["status"] == "no_data" and corrected["status"] == "success" and not after)
        if label == "swap":
            _require(
                original["status"] == corrected["status"] == "success"
                and delta["effect"] == "same_size_swap"
                and not after
            )
        if label == "outside":
            _require(delta["effect"] == "rows_to_empty" and after["check"] == "window")
        if projected := note["if_aligned"]:
            _require(after and all(after[k] == v for k, v in projected.items()))
        if label == "switched_filter":
            _require(prior == "include" and projected["check"] == after["check"] == "exclude")
        if label == "still_filtered":
            _require(prior == after["check"] == "include" and delta["effect"] == "unchanged")
        reports.append(
            {
                "case": label,
                "text_only": prior,
                "observed": note,
                "original_status": original["status"],
                "aligned_check": after and after["check"],
                "aligned_status": corrected["status"],
            }
        )
    return {
        "sha": pinned.SHA,
        "synthetic": True,
        "summary": {
            "pairs": len(reports) * 4,
            "masked_source_failures": len(reports) * 2,
            "effects": dict(Counter(item["observed"]["delta"]["effect"] for item in reports)),
        },
        "cases": reports,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    data = reproduce(args.source)
    print(json.dumps(data if args.json else data["summary"], indent=2))


if __name__ == "__main__":
    main()
