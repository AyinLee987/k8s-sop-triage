"""Measure visible content after a time repair when another argument is the string null."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (0, 1)]

import log_optional_previews as options
import log_time_counterfactual as paired

from triage import dispatch_review, holmes_io, log_retry_bounds, log_stages

_MARKERS = ("EVENT_SLOW", "EVENT_EXCEPTION", "EVENT_FIELD")


def _require(ok):
    if not ok:
        raise ValueError("inconsistent filter replay")


def _freeze(messages):
    ends = [i for i, m in enumerate(messages, 1) if m["role"] == "assistant"]
    for row, original, changed in options._freeze(messages):
        if row["choice"] != "open_end":
            continue
        params = holmes_io.parse_object(original)
        fields = [k for k in ("filter", "exclude_filter") if params.get(k) == "null"]
        if not fields:
            continue
        _require(len(fields) == 1 and row["state"] == "held" and changed is None)
        prefix = messages[: ends[row["turn"] - 1]]
        review = dispatch_review.plan(prefix, static_checks=True)
        hints = [
            n.summary for n in review.items if n.summary["issued"] == row["issued"]
        ]
        (hint,) = hints
        note = dispatch_review._literal_filter_note(params)
        _require(note and note in hint["advice"] and hint["action"] == "verify")
        _require(params["end_time"] == "null")
        yield {**row, "field": fields[0]}, original, params


def _input(params):
    # Keep the other filter intact. Only literal alternatives are safe to replay.
    word = "synthetic"
    if params["filter"] and params["filter"] != "null":
        word = params["filter"].split("|")[0]
    _require("null" not in word.lower())
    texts = ("timeout", "NullPointerException", "value=null")
    stamp = paired.pinned._at(3599000)
    return [
        f"[synthetic/server] {stamp} {word} {text} {marker}"
        for text, marker in zip(texts, _MARKERS, strict=True)
    ]


def _compare(invoke, row, original, params):
    field = row["field"]
    timed = {**params, "end_time": None}
    _require(log_stages._scope(timed) and timed["limit"] >= 3)
    _require(timed["start_time"].startswith("-") and int(timed["start_time"]) < -1)
    if any(
        timed[k] and not log_retry_bounds._literals(timed[k])
        for k in ("filter", "exclude_filter")
    ):
        return {"tested": False}
    # A diagnostic control, never proposed as an edit. Removing an intentional
    # exclusion would itself lose the requested scope.
    control = {**timed, field: None}
    lines = _input(params)
    data = "\n".join(lines)
    include = field == "filter"
    visible = _MARKERS[1:] if include else _MARKERS[:1]
    failed, _ = invoke(original, data)
    selected, _ = invoke(json.dumps(timed), data, expected=visible)
    cleared, _ = invoke(json.dumps(control), data, expected=_MARKERS)
    _require(failed == "error" and selected == cleared == "success")
    hidden = 0 if include else 1
    missing, _ = invoke(json.dumps(timed), lines[hidden], expected=())
    recovered, _ = invoke(
        json.dumps(control), lines[hidden], expected=(_MARKERS[hidden],)
    )
    _require(missing == "no_data" and recovered == "success")
    return {
        "tested": True,
        "mixed": {"status": selected, "shown": len(visible), "control": len(_MARKERS)},
        "exception_visible": _MARKERS[1] in visible,
        "isolated": {
            "row": "timeout" if include else "exception",
            "status": missing,
            "control": recovered,
        },
    }


def run(source):
    audit = options.audit
    groups = {
        "pilots": (audit.pilots._tools(raw) for _, raw in audit.pilots._verified()),
        "learning_and_incident": audit.archive._records(),
    }
    invoke = paired._dispatcher(source, markers=_MARKERS)
    rows = []
    for name, records in groups.items():
        for number, (messages, calls) in enumerate(records, 1):
            candidates = list(_freeze(messages))
            if not candidates:
                continue
            receipts = {r["issued"]: r for r in audit._trace(messages, calls)}
            for row, original, params in candidates:
                receipt = receipts[row["issued"]]
                _require(
                    receipt["issue"] == "time"
                    and receipt["turn"] == row["turn"]
                    and receipt["static_reason"] == "literal_end_time"
                    and receipt["evidence"] == "strict"
                )
                outcome = _compare(invoke, row, original, params)
                rows.append({"source": name, "trace": number, **row, **outcome})
    fields = Counter(r["field"] for r in rows)
    checked = [r for r in rows if r["tested"]]
    _require(fields == {"filter": 1, "exclude_filter": 7} and len(checked) == 6)
    return {
        "version": 1,
        "sha": paired.pinned.SHA,
        "model_calls": 0,
        "synthetic_logs": True,
        "literal_fields": fields,
        "tested": len(checked),
        "held_opaque": len(rows) - len(checked),
        "mixed_shown": sum(r["mixed"]["shown"] for r in checked),
        "mixed_control": sum(r["mixed"]["control"] for r in checked),
        "exception_filtered": sum(not r["exception_visible"] for r in checked),
        "requests": rows,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", required=True, type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(run(args.source), sort_keys=True))
    except Exception:  # noqa: BLE001 - upstream errors may expose private inputs
        sys.exit("Could not verify literal filter controls.")
