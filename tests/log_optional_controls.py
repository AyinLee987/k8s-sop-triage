"""One variable at a time, on synthetic rows with digest-pinned Holmes dispatch and filtering."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (0, 1)]

import log_optional_previews as options
import log_time_counterfactual as paired

from triage import holmes_io, log_arguments, log_retry_bounds


def _require(ok):
    if not ok:
        raise ValueError("inconsistent log controls")


def _quotes(api, invoke, delayed, original, changed):
    issue = log_arguments.lookback_filter(original)
    _require(issue and issue.quoted == changed and len(original) + 2 == len(changed))
    params = holmes_io.parse_object(changed)
    _require(holmes_io._same_json(params, issue.params))
    # The two archived filters have literal alternatives. Do not run arbitrary patterns.
    for key in ("filter", "exclude_filter"):
        _require(params[key] and log_retry_bounds._literals(params[key]))
    results = {}
    for group, expected in (
        ("inside", paired._VISIBLE),
        ("outside", ()),
        ("excluded", ()),
    ):
        lines = paired._lines(params, outside=group == "outside")
        if group == "excluded":
            # Leave the same tokens inside the window and make each line match the exclusion too.
            word = params["exclude_filter"].split("|")[0]
            lines = "\n".join(f"{line} {word}" for line in lines.splitlines())
        history = []
        failed = paired.upstream._step(api, original, "before", history)
        _require(
            failed
            == {
                "status": "missing_namespace",
                "params": 0,
                "warnings": 1,
                "backend_calls": 0,
            }
        )
        _require(len(history) == 1 and history[0]["result"]["params"] == {})
        early, first = invoke(changed, lines, expected=expected)
        later, retry = invoke(changed, lines, history, expected=expected)
        _require(early == later == ("success" if expected else "no_data"))
        _require(first["result"]["data"] == retry["result"]["data"])
        results[group] = {"original": "error", "preview": early, "retry": later}
        if group == "inside":
            # Distinct control, not part of the quote edit. Keep the decision second fixed.
            anchored = json.dumps(
                {**params, "end_time": paired.pinned._at(3600 * 1000)}
            )
            delayed(changed, lines, history, expected=expected[1:])
            delayed(anchored, lines, history, expected=expected)
            results["rows"] = {
                "immediate": len(expected),
                "open_after_1s": len(expected[1:]),
                "fixed_after_1s": len(expected),
            }
    return results


def _summary(rows):
    counts = Counter()
    for row in rows:
        counts["previews"] += 1
        for key in ("inside", "outside", "excluded"):
            if case := row.get(key):
                _require(
                    case["original"] == "error" and case["preview"] == case["retry"]
                )
                counts[key + "_" + case["preview"]] += 1
        timing = row["rows"]
        counts["lost_edge"] += timing["open_after_1s"] < timing["immediate"]
        counts["preserved_edge"] += timing["fixed_after_1s"] == timing["immediate"]
    return dict(counts)


def run(source):
    api = paired.upstream.load(source)
    invoke = paired._dispatcher(source)
    delayed = paired._dispatcher(source, delay=1)
    rows = []
    for item, original, changed in options._cases():
        if item["state"] == "held":
            _require(changed is None)
            continue
        _require(item["state"] == "ready" and changed)
        if item["choice"] == "open_end":
            result = paired._exercise(invoke, delayed, original, changed)
        else:
            _require(item["choice"] == "lookback_filter")
            result = _quotes(api, invoke, delayed, original, changed)
        rows.append({**item, **result})
    groups = {}
    for key in ("open_end", "lookback_filter"):
        groups[key] = _summary(row for row in rows if row["choice"] == key)
    _require(
        groups["open_end"]["previews"] == 25
        and groups["lookback_filter"]["previews"] == 2
    )
    return {
        "version": 1,
        "sha": paired.pinned.SHA,
        "synthetic_logs": True,
        "model_calls": 0,
        "groups": groups,
        "requests": rows,
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--source", type=Path, required=True)
    args = cli.parse_args()
    try:
        print(json.dumps(run(args.source), sort_keys=True))
    except Exception:  # noqa: BLE001 - never print a validation error containing private parameters
        sys.exit("Could not verify the optional log controls.")
