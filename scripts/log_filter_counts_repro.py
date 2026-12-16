"""Measure a single synthetic log fetch and check each estimate in a separate replay."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import log_stages_repro as stages
from scripts import log_window_repro as pinned
from triage import log_filter_counts, log_relaxation


def _require(ok):
    if not ok:
        raise ValueError("unexpected pinned log comparison")


def _observe(api, case, observer):
    """Only shadow the isolated, hash-checked in-memory test module."""
    windows, counts = [], []
    namespace = api.filter_logs.__globals__

    def clock(**kwargs):
        window = api.TimeFilter(**kwargs)
        windows.append((window.start_ms, window.end_ms))
        return window

    def capture(logs, params):
        result = api.filter_logs(logs, params)
        _require(len(windows) == int(case.window))
        counts.append(observer(logs, params.model_dump(), windows[0] if windows else None, result))
        return result

    # render_wire uses the API object for the two fetch stubs; the filter and
    # its constructor are looked up inside the extracted upstream namespace.
    parser = api._parse_kubectl_logs
    reads = []

    def counted(parser_self, text):
        reads.append(1)
        return parser(parser_self, text)

    with (
        patch.dict(namespace, filter_logs=capture, TimeFilter=clock),
        patch.object(api, "_parse_kubectl_logs", counted),
    ):
        observed = stages.render(api, case)
        _require(len(reads) == 2)
    _require(len(counts) == 1 and counts[0] is not None)
    return observed, counts[0]


def _check(api, case, *, empty=False):
    observer = log_filter_counts.observe_empty if empty else log_filter_counts.observe
    observed, counts = _observe(api, case, observer)
    params, status, _ = observed
    _require(observed == stages.render(api, case))
    measured = stages._measure(api, observed, case)
    _require(
        [counts[k] for k in ("total", "matched", "excluded")]
        == [measured[k] for k in ("total", "after_include", "excluded")]
    )
    options = counts["options"]
    for option in options:
        if option.get("method") == "withheld":
            _require(empty and "eligible" not in option)
            continue
        change = {"include" if k == "filter" else "exclude": None for k in option["clear"]}
        control = replace(case, **change)
        item = stages._measure(api, stages.render(api, control), control)
        _require(item["before_limit"] == option["eligible"] and item["shown"] == option["shown"])
        _require(item["removed_by_time"] == option["outside"])
    if status == "no_data":
        ranges = log_relaxation.compare(params, **{k: counts[k] for k in ("total", "matched", "excluded")})
        for old, new in zip(ranges["options"], options[1:], strict=True):
            _require(old["clear"] == new["clear"])
            if new.get("method") == "withheld":
                continue
            lo, hi = old["eligible"]
            _require(lo <= new["eligible"] <= hi)
            gap = options[-1]["eligible"] - new["eligible"]
            lo, hi = old["additional_if_clear_both"]
            _require(lo <= gap <= hi)
    return observed, counts


def examples():
    return {
        **stages.examples(),
        "none_inside": stages.Case(((-500, "ok"), (1500, "ok")), include="null", exclude="null"),
        "both_groups": stages.Case(
            ((200, "ok"), (230, "null"), (1200, "null")), include="null", exclude="null"
        ),
        "no_container_time": stages.Case(((None, "ok"), (1400, "ok")), include="null"),
        "alternate": stages.Case(
            ((0, "alpha"), (1000, "Beta"), (300, "zzz")), include="alpha|BETA", exclude="eta|alpha"
        ),
    }


def reproduce(source):
    api = pinned._load(source)
    output = {}
    pages = []
    for name, case in examples().items():
        response, counts = _check(api, case)
        if name in stages.PAIR:
            pages.append(response)
        output[name] = counts
    _require(len(pages) == 2 and pages[0] == pages[1])
    _require(
        [[r["eligible"] for r in output[k]["options"]] for k in stages.PAIR] == [[0, 0, 1, 1], [0, 1, 0, 1]]
    )
    return {
        "sha": pinned.SHA,
        "synthetic": True,
        "observed_fetches": len(output),
        "count_checks": sum(len(r["options"]) for r in output.values()),
        "same_reply": list(stages.PAIR),
        "cases": output,
    }


def empty_patterns(source):
    api = pinned._load(source)
    cases = {
        "complex_only": stages.Case(((None, "ok"), (251, "ok"), (1201, "fail")), include="fa.l"),
        "retain_simple_exclude": stages.Case(
            ((299, "ok"), (221, "ok retry"), (1400, "fail")), include="fa.l", exclude="retry"
        ),
        "retain_simple_include": stages.Case(
            ((299, "ok"), (388, "fail retry"), (1300, "fail")), include="fail", exclude="re.ry"
        ),
        "both_unknown": stages.Case(
            ((299, "ok"), (225, "fail retry"), (1100, "fail")), include="fa.l", exclude="re.ry"
        ),
        "all_input_matched": stages.Case(
            ((235, "fail retry"), (1200, "fail")), include="fa.l", exclude="retry"
        ),
        "simple": stages.examples()["exclude_restores"],
    }
    results = {name: _check(api, case, empty=True)[1] for name, case in cases.items()}
    return {
        "sha": pinned.SHA,
        "synthetic": True,
        "cases": results,
        "withheld": sum(o.get("method") == "withheld" for r in results.values() for o in r["options"]),
        "checked": sum("eligible" in o for r in results.values() for o in r["options"]),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--empty-patterns", action="store_true")
    args = parser.parse_args(argv)
    try:
        report = empty_patterns(args.source) if args.empty_patterns else reproduce(args.source)
    except (ValueError, TypeError, ImportError, AttributeError, OSError, KeyError):
        parser.error("cannot verify local pinned log filter or comparisons")
    print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
