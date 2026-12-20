"""Compare the first visible page against a later fully explicit retry on a local pinned log source."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from itertools import product
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import incident_drift
from scripts import log_filter_forms as forms
from triage import decision_drift, drift_log_followup, holmes_io, log_preview
from triage.redecision import require

_REQUIRED = {key: forms._BASE[key] for key in ("namespace", "pod_name")}
_DEFAULTS = dict.fromkeys(("filter", "exclude_filter", "start_time", "end_time", "limit"))
_ALL = [text for _, text in forms._ROWS]


def _variants():
    for supplied, rows in (
        ({}, _ALL),
        ({"start_time": "-300", "filter": "null"}, ["C Null"]),
        ({"start_time": forms._BASE["start_time"], "end_time": forms._BASE["end_time"]}, _ALL[1:4]),
    ):
        optional = sorted(_DEFAULTS.keys() - supplied.keys())
        for mask in product((False, True), repeat=len(optional)):
            explicit = dict.fromkeys(k for k, keep in zip(optional, mask, strict=True) if keep)
            yield _REQUIRED | explicit | supplied, rows


def _trial(api, origins, params, expected, *, retry=None):
    """The second page is the countercheck. Both calls get the exact same nonempty rows."""
    full = _DEFAULTS | params
    follow = []
    for sent, cid in ((params, "next"), (retry or full, "retry")):
        draft, msg, result, saved = forms._call(api, sent, cid)
        require(result.status.value == "success" and holmes_io._same_json(result.params, _DEFAULTS | sent))
        require(log_preview.split_output(result.data)[0].strip().splitlines() == expected)
        follow.append((draft, msg, saved))
    if retry is None:
        require(follow[0][2]["result"]["data"] == follow[1][2]["result"]["data"])
    counts = Counter(trials=1)
    for kind, (first, receipt, _, original) in origins.items():
        history = [
            first,
            receipt,
            *(msg for pair in follow for msg in pair[:2]),
            {"role": "assistant", "content": "done"},
        ]
        raw = {"messages": history, "tool_calls": [follow[1][2], follow[0][2], original], "result": "done"}
        before = holmes_io.parse_json(json.dumps(raw))
        report = decision_drift.locate(history, compacted=False)
        require(report and report["last"] == "answer")
        if kind == "filters":
            [check] = report["filter_checks"]
            counts["query"] += check["first_query"] == [2]
            counts["filter_rows"] += check["first_rows"] == [2]
            counts["filter_hits"] += check["first_match"] == [2]
        else:
            pages = drift_log_followup.trace(history, report["time_checks"])
            counts["time_rows"] += len(pages) == 1 and pages[0]["issued"] == 2 and pages[0]["first_rows"]
            links = incident_drift._links(raw, decision_drift.verified_actions(report))
            counts["handoff"] += len(links) == 1 and links[0]["issued"] == links[0]["archive"] == 2
        require(holmes_io._same_json(holmes_io.parse_json(json.dumps(raw)), before))
    return counts


def _origins(api):
    origins = {
        "filters": forms._call(api, forms._BASE | forms._PAIR, "first"),
        "time": forms._call(api, forms._BASE | {"end_time": "null"}, "bad-time"),
    }
    require(origins["filters"][2].status.value == "no_data" and origins["time"][2].status.value == "error")
    return origins


def _clocks(api, origins):
    fixed = _DEFAULTS | forms._BASE
    counts = Counter()
    for hours in (0, 8, -5):
        zone = timezone(timedelta(hours=hours))
        shifted = {
            k: datetime.fromisoformat(fixed[k]).astimezone(zone).isoformat() if hours else fixed[k]
            for k in ("start_time", "end_time")
        }
        # Same instants, different footer spelling. A UTC retry must not displace the first page.
        counts.update(_trial(api, origins, fixed | shifted, _ALL[1:4], retry=fixed))
    for seconds in (86400, 86401, 604800):
        args = fixed | {"start_time": str(-seconds), "end_time": None}
        counts.update(_trial(api, origins, args, _ALL))
    require(len(counts) == 6 and set(counts.values()) == {6})
    # The tool's advertised week is a default, not a maximum duration.
    for seconds in (604801, 999999999):
        args = fixed | {"start_time": str(-seconds), "end_time": None}
        require(set(_trial(api, origins, args, _ALL).values()) == {1})
    return dict(counts)


def _anchored(api, origins):
    fixed = _DEFAULTS | forms._BASE
    counts = Counter()
    for duration, end, expected in (
        ("-300", fixed["end_time"], _ALL[1:4]),
        ("-300", "2026-02-01T20:12:00+08:00", _ALL[1:4]),
        ("-300", "2026-02-01T12:15:00Z", _ALL[-2:]),
        ("-86400", fixed["end_time"], _ALL[:4]),
    ):
        args = fixed | {"start_time": duration, "end_time": end}
        counts.update(_trial(api, origins, args, expected))
    require(len(counts) == 6 and set(counts.values()) == {4})
    # This synthetic request returns one row but its end has not arrived yet.
    future = fixed | {"start_time": "-300", "end_time": "2026-02-01T12:16:00Z"}
    rejected = _trial(api, origins, future, _ALL[-1:])
    require(rejected == Counter(trials=1, query=1))
    return dict(counts)


def reproduce(source, argument_source=None):
    api = forms.fixture(source, argument_source)
    origins = _origins(api)
    counts = Counter()
    for params, expected in _variants():
        counts.update(_trial(api, origins, params, expected))
    require(len(counts) == 6 and set(counts.values()) == {48})
    return {
        "sha": forms.log_window_repro.SHA,
        "synthetic": True,
        "first_page": dict(counts),
        "clock_cases": _clocks(api, origins),
        "anchored_cases": _anchored(api, origins),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--argument-source", type=Path)
    args = parser.parse_args()
    print(json.dumps(reproduce(args.source, args.argument_source), sort_keys=True))
