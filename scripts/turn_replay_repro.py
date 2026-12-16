"""Check every decision boundary of the offline FL replay. Emit aggregate counts only."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import trajectory_cost
from triage import holmes_io, trajectory, turn_replay

_COORDS = ("call", "turn", "visible_from", "tool")
_RESPONSES = ("verified", "unverified", "conflict")
_RESULT_FIELDS = {
    "response", "window_s", "before_zero_match", "empty", "query_facts", "endpoint_reply",
    "log_reply", "cart_reply", "service_reply", "overlap_reply", "cart_retry",
}


def _require(ok):
    if not ok:
        raise ValueError("inconclusive decision replay")


def _project(raw, trace, coordinates):
    result = turn_replay.project(raw, trace)
    events = result.get("events")
    _require(result.get("available") is True and isinstance(events, list) and len(events) == len(coordinates))
    for event, expected in zip(events, coordinates, strict=True):
        _require(event.get("response") in _RESPONSES)
        for key in _COORDS:
            _require(holmes_io._same_json(event.get(key), expected[key]))
    return events


def _other(text):
    return "[replacement]" if text != "[replacement]" else "[alternative]"


def _request(req):
    fn = req["function"]
    # Preserve the ID and tool, change the future arguments even for empty requests.
    args = '{"synthetic":true}' if fn.get("arguments") != '{"synthetic":true}' else "{}"
    return {**req, "function": {**fn, "arguments": args}}


def _alternatives(messages, turns, final):
    """Precompute one alternate suffix. A tool message becomes visible at the next decision."""
    turn = 0
    for index, message in enumerate(messages):
        if message["role"] == "assistant":
            turn += 1
            if index == len(messages) - 1:
                # The conclusion cannot supply evidence even at the last decision.
                yield turns + 1, {**message, "content": final}
                continue
            other = {**message, "content": _other(message.get("content"))}
            if message.get("tool_calls"):
                other["tool_calls"] = [_request(req) for req in message["tool_calls"]]
            yield turn, other
        elif message["role"] == "tool":
            yield turn + 1, {**message, "content": _other(message.get("content"))}
        else:
            yield 0, message
    _require(turn == turns)


def _archive(raw):
    calls = []
    for call in raw["tool_calls"]:
        status = "error" if call["result"].get("status") == "success" else "success"
        calls.append({**call, "result": {"status": status, "params": {}, "data": "[replacement]"}})
    return {**raw, "tool_calls": calls}


def _request_fields(event):
    # New fields default to request-time checks. Never silently skip a new feature.
    return {k: v for k, v in event.items() if k not in _RESULT_FIELDS}


def _check_prefix(original, changed, turn, totals):
    issued = visible = 0
    for before, after in zip(original, changed, strict=True):
        if before["turn"] > turn:
            continue
        issued += 1
        if before["visible_from"] <= turn:
            _require(holmes_io._same_json(before, after))
            visible += 1
        else:
            _require(holmes_io._same_json(_request_fields(before), _request_fields(after)))
    totals["prefix_checks"] += 1
    totals["request_checks"] += issued
    totals["response_checks"] += visible
    totals["mixed_turns"] += int(0 < visible < issued)
    totals["future_requests_replaced"] += len(original) - issued
    totals["future_responses_replaced"] += len(original) - visible
    totals["finals_replaced"] += 1


def check(raw):
    """Use one full review. Subsequent rounds get coordinates without hindsight annotations."""
    trace = trajectory.review(raw)
    turns = trace["turns"]
    coordinates = [{k: event[k] for k in _COORDS} for event in trace["events"]]
    _require(coordinates and all(0 < e["turn"] < e["visible_from"] <= turns for e in coordinates))
    original = _project(raw, trace, coordinates)
    geometry = {"turns": turns, "events": coordinates}
    _require(holmes_io._same_json(original, _project(raw, geometry, coordinates)))
    _require(holmes_io._same_json(original, _project(_archive(raw), trace, coordinates)))

    messages = holmes_io.history(raw)
    aliases = [key for key in ("messages", "conversation_history") if raw.get(key)]
    final = _other(messages[-1].get("content"))
    base = {**raw, **{key: final for key in ("result", "analysis") if key in raw}}
    alternatives = list(_alternatives(messages, turns, final))
    totals = Counter(runs=1, turns=turns, calls=len(original), archive_results_replaced=len(original))
    for label in _RESPONSES:
        totals[label] = sum(e["response"] == label for e in original)
    for turn in range(1, turns + 1):
        # Replace only references in this new list. Do not copy large tool bodies or
        # edit any source message. Both aliases must describe the same experiment.
        history = [m if at <= turn else alt for m, (at, alt) in zip(messages, alternatives, strict=True)]
        case = {**base, **dict.fromkeys(aliases, history)}
        changed = _project(case, geometry, coordinates)
        _check_prefix(original, changed, turn, totals)
    return dict(totals)


def reproduce():
    totals = Counter()
    for path in trajectory_cost.sources(trajectory_cost.DEFAULT):
        totals.update(check(holmes_io.read_response(path)))
    _require(totals["runs"] and totals["prefix_checks"] == totals["turns"])
    return {"version": 1, "counts": dict(totals)}


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        # Even rejected command-line arguments can include private paths.
        self.exit(2, "Supply only --out with a new filename.\n")


def main(argv=None):
    cli = _Parser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--out", required=True, type=Path)
    args = cli.parse_args(argv)
    try:
        if args.out.exists() or args.out.is_symlink():
            cli.error("use a new filename")
        result = reproduce()
        report = json.dumps(result, indent=2, allow_nan=False) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as dest:
            dest.write(report)
    except Exception:  # noqa: BLE001 - never print paths, tool contents or model output
        cli.exit(2, "Cannot verify the complete offline replay or write the report.\n")
    print(json.dumps(result["counts"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
