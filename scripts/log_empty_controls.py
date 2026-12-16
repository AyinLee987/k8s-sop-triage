"""Compare empty-page retries on fixed synthetic input and after one input change.

Runs the hash-checked Holmes parser, filter and formatter only. Every call is
independent, with no live clock, backend, repeated-call guard or model.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import log_stages_repro as stages
from scripts import log_window_repro as pinned
from triage.log_stages import parse_page

_SHORT = (500, 830)
_SECOND = (0, 1000)
_WIDE = (0, 2000)
_PAIR = ("time_inside", "time_outside")
_COUNTERS = ("total", "after_include", "excluded", "removed_by_time", "shown", "shown_without_prefix_time")


def _controls():
    # Each tuple records the actual input, requested container-clock interval
    # and hand-counted expectations in _COUNTERS order.
    miss = stages.Case(((250, "ok"), (400, "ok retry"), (750, "ok")), exclude="retry", limit=1)
    # The new line fits BOTH windows. Only the supplied snapshot changes.
    added = replace(miss, rows=miss.rows + ((900, "error"),))
    blocked = replace(miss, rows=((250, "error retry"), (612, "error retry"), (1800, "ok")))
    short = replace(miss, rows=((612, "ok"),))
    fixed = replace(short, include="ok")
    inside = replace(short, rows=((612, "error"),))
    outside = replace(short, rows=((1612, "error"),))
    untimed = replace(inside, rows=((None, "error"), *inside.rows))
    no_match = (3, 0, 0, 0, 0, 0)
    all_excluded = (3, 2, 2, 0, 0, 0)
    time_drop = (1, 1, 0, 1, 0, 0)
    return {
        "include_zero": {
            "baseline": (miss, _SECOND, no_match),
            "expand": (miss, _WIDE, no_match),
            "raise_limit": (replace(miss, limit=5), _SECOND, no_match),
            "remove_exclude": (replace(miss, exclude=None), _SECOND, no_match),
            "change_include": (replace(miss, include="ok"), _SECOND, (3, 3, 1, 0, 1, 0)),
            "new_input": (added, _SECOND, (4, 1, 0, 0, 1, 0)),
            "expand_new_input": (added, _WIDE, (4, 1, 0, 0, 1, 0)),
        },
        "exclude_all": {
            "baseline": (blocked, _SECOND, all_excluded),
            "expand": (blocked, _WIDE, all_excluded),
            "raise_limit": (replace(blocked, limit=5), _SECOND, all_excluded),
            "remove_exclude": (replace(blocked, exclude=None), _SECOND, (3, 2, 0, 0, 1, 0)),
        },
        "same_second_include": {
            "baseline": (short, _SHORT, (1, 0, 0, 0, 0, 0)),
            "expand": (short, _SECOND, (1, 0, 0, 0, 0, 0)),
            "change_include": (fixed, _SHORT, time_drop),
            "change_include_and_expand": (fixed, _SECOND, (1, 1, 0, 0, 1, 0)),
        },
        "time_inside": {
            "baseline": (inside, _SHORT, time_drop),
            "remove_exclude": (replace(inside, exclude=None), _SHORT, time_drop),
            "raise_limit": (replace(inside, limit=5), _SHORT, time_drop),
            "expand": (inside, _SECOND, (1, 1, 0, 0, 1, 0)),
        },
        "time_outside": {
            "baseline": (outside, _SHORT, time_drop),
            "expand": (outside, _SECOND, time_drop),
        },
        "missing_clock": {"baseline": (untimed, _SHORT, (2, 2, 0, 1, 1, 1))},
    }


def _render(api, case, span):
    # render() normally requests [0, 1000]. Override only that constructor's
    # two inputs, keeping the serialized log lines and the query clock fixed.
    sent = {}

    def parameters(**fields):
        sent.update(fields, start_time=pinned._at(span[0]), end_time=pinned._at(span[1]))
        return api.FetchPodLogsParams(**sent)

    local = SimpleNamespace(**{**vars(api), "FetchPodLogsParams": parameters})
    _, status, text = stages.render(local, case)
    return sent, status, text


def _checked(api, page, case, expected):
    # Verify the actual displayed lines, footer and status against filter_logs,
    # then independently check the fixture counts and the public empty-page reader.
    stats = stages._measure(api, page, case)
    params, status, text = page
    empty = parse_page(params, text)
    if tuple(stats[k] for k in _COUNTERS) != expected or bool(empty) != (status == "no_data"):
        raise ValueError("unexpected synthetic log controls")
    if empty and (empty["total"], empty["matched"], empty["excluded"], empty["outside"]) != expected[:4]:
        raise ValueError("empty-page counters disagree")
    return {
        **{key: stats[key] for key in (*_COUNTERS, "before_limit", "omitted")},
        "status": status,
        "stage": empty["stage"] if empty else None,
    }


def reproduce(source):
    api = pinned._load(source)
    cases, pair = {}, []
    for name, variants in _controls().items():
        group = cases[name] = {}
        initial_rows = variants["baseline"][0].rows
        for key, (case, span, expected) in variants.items():
            page = _render(api, case, span)
            if name in _PAIR and key == "baseline":
                pair.append(page)
            group[key] = {
                **_checked(api, page, case, expected),
                "window_ms": list(span),
                "limit": case.limit,
                "added_rows": len(case.rows) - len(initial_rows),
            }
    if len(pair) != 2 or pair[0] != pair[1]:
        raise ValueError("the two initial tool pages must agree exactly")
    return {
        "version": 1,
        "sha": pinned.SHA,
        "synthetic": True,
        "calls": sum(map(len, cases.values())),
        "identical_baseline": list(_PAIR),
        "cases": cases,
    }


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--source", required=True, type=Path)
    cli.add_argument("--out", required=True, type=Path)
    args = cli.parse_args(argv)
    try:
        if args.out.exists() or args.out.is_symlink():
            cli.error("use a new filename")
        result = reproduce(args.source)
        text = json.dumps(result, indent=2, allow_nan=False)
        with args.out.open("x", encoding="utf8", newline="\n") as dest:
            dest.write(text + "\n")
    except (ValueError, OSError, ImportError, TypeError, KeyError, AttributeError):
        cli.exit(2, "Cannot verify the synthetic log controls or write the report.\n")
    print(json.dumps({"calls": result["calls"], "cases": len(result["cases"])}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
