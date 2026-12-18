"""Show that equal-sized delayed pages can contain different synthetic events."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (0, 1)]

import log_optional_previews as options
import log_time_counterfactual as paired

from triage import dispatch_draft, holmes_io, log_precision, log_time

_NOW = paired.pinned._at(3600000, offset_h=8)
_NEW = "EVENT_NEXT_SECOND"
_MARKERS = (*paired._MARKERS, _NEW)


def _require(ok):
    if not ok:
        raise ValueError("inconsistent anchored preview")


def _freeze(messages):
    ends = [i for i, msg in enumerate(messages, 1) if msg["role"] == "assistant"]
    for row, original, edited in options._freeze(messages):
        pos = row["position"]
        prefix = messages[: ends[row["turn"] - 1]]
        draft = dispatch_draft.preview_log_at(prefix, position=pos, as_of=_NOW)
        _require(row["state"] == draft.state)
        if draft.state != "ready":
            _require(draft.message is None)
            yield row, original, None, None
            continue
        _require(draft.positions == (pos,))
        fixed = draft.message["tool_calls"][pos - 1]["function"]["arguments"]
        dispatch_draft._verify_delta(prefix[-1], draft.message, {pos: fixed})
        before, after = map(holmes_io.parse_object, (edited, fixed))
        start, end = (
            log_time.timestamp_ns(after[k]) for k in ("start_time", "end_time")
        )
        _require(
            end == paired._NOW * log_time.NS
            and start == end + int(before["start_time"]) * log_time.NS
        )
        _require(
            holmes_io._same_json(
                before, {**after, "start_time": before["start_time"], "end_time": None}
            )
        )
        yield row, original, edited, fixed


def _visible(saved, tokens):
    body = saved["result"]["data"]
    present = {token for token in _MARKERS if token in body}
    _require(present == set(tokens) and all(body.count(t) == 1 for t in tokens))
    return present


def _compare(row, original, edited, fixed, early, late, api):
    # Three matching markers at the decision time. Add one new match only
    # when the simulated clock advances. Retain every previous input line.
    params = holmes_io.parse_object(edited)
    lines = paired._lines(params, outside=False)
    word = (params["filter"] or "synthetic").split("|")[0]
    arrived = f"[synthetic/server] {paired.pinned._at(3601000)} {word} {_NEW}"
    history = []
    if row["choice"] == "open_end":
        failure, saved = early(original, lines)
        _require(failure == "error")
        history.append(saved)
    else:
        refused = paired.upstream._step(api, original, "before", history)
        _require(
            refused["status"] == "missing_namespace" and not refused["backend_calls"]
        )
    _require(len(history) == 1)
    _, ref = early(edited, lines, expected=paired._VISIBLE)
    _, at_decision = early(fixed, lines, expected=paired._VISIBLE)
    after = lines + "\n" + arrived
    shifted = (*paired._VISIBLE[1:], _NEW)
    _, moving = late(edited, after, list(history), expected=shifted)
    _, anchored = late(fixed, after, list(history), expected=paired._VISIBLE)
    baseline = _visible(ref, paired._VISIBLE)
    shifted_set = _visible(moving, shifted)
    fixed_set = _visible(anchored, paired._VISIBLE)
    _require(_visible(at_decision, paired._VISIBLE) == baseline)
    return {
        "same_count": len(baseline) == len(shifted_set) == len(fixed_set),
        "moving_lost": len(baseline - shifted_set),
        "moving_added": len(shifted_set - baseline),
        "fixed_matches": fixed_set == baseline,
    }


def _check_aliases(source):
    """Require possible duplicates to block even when precision mode is unknown."""
    tool = paired.pinned._load(source)
    original = tool.process_timestamps_to_int
    adapted = log_precision.adapt(original, original.__globals__["to_unix_ms"])
    seconds = (1709251147, 1709251207)
    interval = tuple(t * log_time.NS for t in seconds)
    for left, right, both in (
        ("-60", "2024-03-01T00:00:07.900Z", True),
        ("2024-03-01T05:45:07.900+05:45", "-60", True),
        ("1709251147", "2024-03-01T00:00:07.001Z", True),
        ("2024-03-01T00:00:07.900Z", "2024-02-29T23:59:07.025Z", False),
        ("+1709251147", "1709251207 ", True),
        ("1_709_251_147", "1709251207", True),
    ):
        params = tool.FetchPodLogsParams(
            namespace="synthetic", pod_name="synthetic", start_time=left, end_time=right
        )
        _require(params.limit is params.filter is params.exclude_filter is None)
        bounds = (params.start_time, params.end_time, tool.DEFAULT_TIME_SPAN_SECONDS)
        _require(original(*bounds) == seconds)
        _require((adapted(*bounds) == seconds) == both)
        _require(dispatch_draft._same_interval(params.model_dump(), interval))


def run(source):
    _check_aliases(source)
    api = paired.upstream.load(source)
    early = paired._dispatcher(source, markers=_MARKERS)
    late = paired._dispatcher(source, delay=1, markers=_MARKERS)
    audit = options.audit
    groups = {
        "pilots": (audit.pilots._tools(b) for _, b in audit.pilots._verified()),
        "learning_and_incident": audit.archive._records(),
    }
    rows = []
    for name, records in groups.items():
        for i, (messages, calls) in enumerate(records, 1):
            pending = list(_freeze(messages))
            receipts = {r["issued"]: r for r in audit._trace(messages, calls)}
            for row, original, edited, fixed in pending:
                saved = receipts[row["issued"]]
                _require(
                    saved["turn"] == row["turn"]
                    and saved["static_action"] == "verify"
                    and saved["static"] == "match"
                )
                outcome = (
                    _compare(row, original, edited, fixed, early, late, api)
                    if fixed
                    else {}
                )
                rows.append({"source": name, "trace": i, **row, **outcome})
    states = Counter(r["state"] for r in rows)
    _require(states == {"held": 20, "ready": 27})
    return {
        "version": 1,
        "synthetic_logs": True,
        "model_calls": 0,
        "sha": paired.pinned.SHA,
        "inputs": states,
        "same_count": sum(r.get("same_count", False) for r in rows),
        "moving_changed": sum(
            bool(r.get("moving_lost") and r.get("moving_added")) for r in rows
        ),
        "fixed_matches": sum(r.get("fixed_matches", False) for r in rows),
        "requests": rows,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", required=True, type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(run(args.source), sort_keys=True))
    except Exception:  # noqa: BLE001 - don't export tool data on error
        sys.exit("Could not verify the anchor comparison.")
