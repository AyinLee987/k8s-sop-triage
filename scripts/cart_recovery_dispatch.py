"""Run a log-to-Service recovery with the pinned Holmes dispatcher and fixed local data."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from scripts import cart_service_assist as control
from scripts import log_stages_repro as pages
from triage import (
    cart_feedback,
    cart_focus,
    cart_recovery_assist,
    holmes_io,
    log_preview,
)

cart = control.cart
window = control.window
_require = control._require


class _Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return (pages.pinned.BASE + timedelta(seconds=17)).astimezone(tz)


def _requests(style):
    params = dict(cart.pages._ARGS)
    if style == "completion":
        params.update(filter="request complete", exclude_filter=None, limit=6)
        keys = range(3, 5)
    else:
        _require(style == "exclusion")
        keys = range(9)
    pattern = cart_focus._events_pattern(cart_focus._pattern([f"synthetic-{i}" for i in keys]))
    return params, {**params, "filter": pattern, "exclude_filter": None}


def _views(api, text, style):
    first, later = _requests(style)
    rows = [s[s.index("{") :] for s in text.splitlines()[cart.pages._NOISE :]]
    _require(len(rows) == 39)
    source = rows[21:]
    targets = source[6:10] if style == "completion" else source
    picked = [s for s in targets if holmes_io.parse_object(s)["message"] != "probe"]
    visible = source[1::2][-6:] if style == "completion" else [*rows[:21], *source[1::2]]
    output = []
    for params, expected in ((first, visible), (later, picked)):
        args, status, body = pages.render_wire(api, params, text, clock=_Clock)
        _require(status == "success" and log_preview.split_output(body)[0].splitlines() == expected)
        output.append((args, body))
    return output


def _logs(session, batch, expected):
    api = session.api
    (call,) = batch["tool_calls"]
    params, body = expected
    _require(call["function"]["name"] == cart_feedback.TOOL)
    _require(holmes_io._same_json(holmes_io.parse_object(call["function"]["arguments"]), params))
    fetched = []

    def fetch(params):
        _require(holmes_io._same_json(params.model_dump(), expected[0]))
        fetched.append(body)
        return api.structured_type(status="success", params=expected[0], data=body, return_code=0)

    start = len(session.history)
    tool = api.invoke.__self__.tool_executor.get_tool_by_name(cart_feedback.TOOL)
    with patch.object(tool._toolset, "fetch_pod_logs", fetch):
        session.pool.send(api, batch, deepcopy(batch), session.history, window._no_send)
    (receipt,) = session.history[start:]
    control.probe._verified(call, params, receipt, session.pool.messages[-1], fetched, False)
    return [receipt]


def _drive(session, views, mode):
    first, later = views
    batch = {
        "role": "assistant",
        "tool_calls": [
            {
                "id": "entry",
                "type": "function",
                "function": {"name": cart_feedback.TOOL, "arguments": json.dumps(first[0])},
            }
        ],
    }
    _logs(session, batch, first)
    history = session.pool.messages
    original = deepcopy(history)
    actions = []

    def send(batch):
        actions.append(deepcopy(batch))
        if len(actions) == 1:
            return _logs(session, batch, later)
        _require(len(actions) == 2)
        # The only input for choosing a destination is the requested
        # read. No expected service or RPC is supplied to this callback.
        req = batch["tool_calls"][0]["function"]
        args = holmes_io.parse_object(req["arguments"])
        (name,) = [n for n in cart._PORT if holmes_io._same_json(args, window._args(n, "service", False))]
        session.name = name
        return session.send(batch, window._snapshot(name, mode), window.trial._SIDES)

    result = cart_recovery_assist.run(history, budget=3, dispatch_batch=send)
    _require(holmes_io._same_json(original, history[:2]))
    _require(result.offered == sum(len(batch["tool_calls"]) for batch in actions))
    return original, actions[0], result


def _arm(session, views, mode):
    original, query, result = _drive(session, views, mode)
    _require(result.offered == len(session.history) - 1)
    _require(result.state in ("checked", "ambiguous", "unresolved", "conflict"))
    return original, query, result, control._cost(session)


@contextmanager
def _environment(source, logs_source, jq):
    template = cart.capture.queries._templates(source)["jq"]
    api = cart.capture.coach_dispatch._dispatcher(source)
    drive = window.workers.ordered._compile(source, type(api.structured_type(status="success").status))
    logs = cart.logs_trial.pinned._load(logs_source)
    with cart.capture.table._sandbox(jq, query_tools=True) as folder:

        def new_session(reverse):
            pool = window._Pool(drive, reverse=reverse, adopt=False, projections_only=False)
            return window._Session(api, folder, template, pool, None)

        yield logs, api, new_session


def reproduce(source, logs_source, jq):
    with _environment(source, logs_source, jq) as env:
        return _compare(*env)


def _score(style, case, mode, result, cost):
    _require(style in ("exclusion", "completion") and case in cart._CASES and mode in control._MODES)
    expected = control._EXPECTED.get(case)
    recovered = 9 if style == "exclusion" else 2
    pending = 0 if style == "exclusion" else 4
    counts = {"pending": pending, "unresolved": 0, "conflict": 0, "recovered": 0}
    counts[{"probes": "unresolved", "conflict": "conflict"}.get(case, "recovered")] = recovered
    _require(result.counts == counts)
    if expected:
        _require(result.service == expected and result.state == "checked" and cost["reads"] == 3)
        _require(len(result.evidence) == recovered)
        offset = 22 if style == "exclusion" else 1
        for i, w in enumerate(result.evidence):
            _require(
                (w.original_call, w.original_line, w.lookup_call, w.error_line, w.completion_line)
                == (1, offset + i, 2, 1 + 2 * i, 2 + 2 * i)
            )
            key = {"word_in_description": "quote", "health_in_description": "convert"}.get(case, case)
            _require(w.rpc == cart.pages._NAMES[key])
        summary = result.check.summary
        outcome = window.trial._outcome(summary)
        _require(outcome == window._truth(mode))
        _require(summary["evidence"]["service"][0]["issued"] == 3 and summary["slice_basis"] == 4)
        _require(summary["evidence"]["slice"][0]["issued"] == 4 and not summary["pending"])
    else:
        outcome = {"mixed": "ambiguous", "conflict": "conflict", "probes": "unresolved"}[case]
        _require(result.state == outcome and cost["reads"] == 1 and not result.check and not result.service)
    return outcome


def _compare(logs, api, new_session):
    groups = {}
    for style in ("exclusion", "completion"):
        totals = Counter()
        first = None
        for case in cart._CASES:
            views = _views(logs, cart._wire(case), style)
            for mode in control._MODES:
                pair = []
                for reverse in (False, True):
                    entry, query, result, cost = _arm(new_session(reverse), views, mode)
                    if first is None:
                        first = deepcopy([entry, query])
                    _require(holmes_io._same_json(first, [entry, query]))
                    outcome = _score(style, case, mode, result, cost)
                    pair.append((result, cost, outcome))
                _require(pair[0] == pair[1])
                totals.update(cases=1, **{outcome: 1})
                totals.update(cost)
                totals["service_requests"] += int(bool(result.service)) * 2
                totals["log_requests"] += 1
                totals["pending_targets"] += result.counts["pending"]
                totals["paired_targets"] += result.counts["recovered"]
        groups[style] = totals
    _require(not api.counts.errors and not api.counts.backend_calls)
    return {
        "synthetic": True,
        "model_calls": 0,
        "holmes_ref": cart.capture.upstream.SHA,
        "schedules": 2,
        "per_schedule": groups,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for key in ("source", "logs-source", "jq", "out"):
        parser.add_argument("--" + key, type=Path, required=True)
    args = parser.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        parser.error("use a fresh output path")
    try:
        result = reproduce(args.source, args.logs_source, args.jq)
        encoded = json.dumps(result, allow_nan=False, sort_keys=True, indent=2) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as f:
            f.write(encoded)
    except Exception:  # noqa: BLE001 - hide raw fixtures and paths
        parser.exit(2, "Could not verify log-to-Service recovery.\n")
    print(json.dumps(result["per_schedule"]))


if __name__ == "__main__":
    main()
