"""Replay a cart RPC trigger and two paired Service checks in the pinned tool loop.

Both arms see the same log page and select the same Service. The control
omits the slice port projection. Only generated, independently verified
requests enter the offline workers. Never load an investigation.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import cart_service_dispatch as cart
from scripts import quote_probe_dispatch as probe
from scripts import service_window_dispatch as window
from triage import cart_feedback, cart_service_assist, holmes_io, service_decision

_EXPECTED = {
    "quote": "shippingservice",
    "word_in_description": "shippingservice",
    "convert": "currencyservice",
    "health_in_description": "currencyservice",
    "read": "cartservice",
}
_MODES = ("aligned", *window._CHANGES)


def _require(ok):
    if not ok:
        raise ValueError("unexpected caller-driven service check")


def _log(session, logs, lines):
    api = session.api
    args = {**cart.pages._ARGS, "exclude_filter": None}
    outputs = []

    def fetch(params):
        _require(holmes_io._same_json(params.model_dump(), args))
        text, positions = cart.logs_trial._render(logs, lines, args, "open")
        _require(len(positions) == 39)
        outputs.append(text)
        return api.structured_type(status="success", params=args, data=text, return_code=0)

    name = cart_feedback.TOOL
    call = {"id": "entry", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
    batch = {"role": "assistant", "tool_calls": [call]}
    tool = api.invoke.__self__.tool_executor.get_tool_by_name(name)
    with patch.object(tool._toolset, "fetch_pod_logs", fetch):
        session.pool.send(api, batch, deepcopy(batch), session.history, window._no_send)
    (receipt,) = session.history
    issued, reply = session.pool.messages
    _require(holmes_io._same_json(issued, batch))
    probe._verified(call, args, receipt, reply, outputs, False)


def _partial(name):
    batch = window._batch(name, window.trial._SIDES)
    for i, call in enumerate(batch["tool_calls"], 1):
        call["id"] = f"service-check-{i}"
    fn = batch["tool_calls"][1]["function"]
    args = holmes_io.parse_object(fn["arguments"])
    args["jq_expr"] = window.partial._FIELDS["slice_partial"][1]
    fn["arguments"] = json.dumps(args)
    return batch


def _arm(session, logs, lines, mode, *, full):
    _log(session, logs, lines)
    messages = session.pool.messages
    prefix = deepcopy(messages)
    # Choose from the log alone, before exposing a fixture to a worker.
    route = cart_service_assist.select(messages)
    if route.state != "selected":
        result = cart_service_assist.run(messages, budget=2, dispatch_batch=window._no_send)
        _require(result.route == route and result.check is None and holmes_io._same_json(messages, prefix))
        return prefix, route, None
    name = route.service
    session.name = name
    snapshot = window._snapshot(name, mode)
    sides = window.trial._SIDES
    if full:

        def send(batch):
            return session.send(batch, snapshot, sides)

        result = cart_service_assist.run(messages, budget=2, dispatch_batch=send)
        _require(result.route == route and result.check.state == "checked" and result.check.offered == 2)
        summary = result.check.summary
    else:
        session.send(_partial(name), snapshot, sides, omit_slice_ports=True)
        summary = service_decision.preview(messages, name, budget=0).summary
    _require(len(messages) == 5 and holmes_io._same_json(messages[:2], prefix))
    _require(summary["slice_basis"] == 3 and summary["evidence"]["service"][0]["issued"] == 2)
    return prefix, route, window.trial._outcome(summary)


def _cost(session):
    messages = session.pool.messages[2:]
    return Counter(
        reads=len(session.history) - 1,
        arguments_bytes=sum(
            len(call["function"]["arguments"].encode()) for m in messages for call in m.get("tool_calls", [])
        ),
        reply_bytes=sum(len(m["content"].encode()) for m in messages if m["role"] == "tool"),
    )


def experiment(api, logs, folder, template, make_pool):
    totals = {"members_only": Counter(), "full": Counter()}
    matrix = {mode: Counter() for mode in _MODES}
    counts = Counter()
    for case in cart._CASES:
        lines = cart.logs_trial.retained._parse(logs, cart._wire(case), cart.pages._POD)
        fields = cart.logs_trial.retained._fields(lines)
        expected = _EXPECTED.get(case)
        for mode in _MODES if expected else ("aligned",):
            pair = []
            for label, stats in totals.items():
                session = window._Session(api, folder, template, make_pool(bool(counts["cases"] % 2)), None)
                prefix, route, outcome = _arm(session, logs, lines, mode, full=label == "full")
                pair.append((prefix, route))
                counts["dispatches"] += len(session.history)
                stats.update(_cost(session))
                if not expected:
                    _require(route.state == ("ambiguous" if case == "mixed" else "no_pair"))
                    _require(outcome is None and len(session.history) == 1)
                    continue
                _require(route.service == expected and len(route.witnesses) == 9 and len(session.history) == 3)
                _require(
                    [(w.issued, w.error_line, w.completion_line) for w in route.witnesses]
                    == [(1, 22 + i * 2, 23 + i * 2) for i in range(9)]
                )
                truth = window._truth(mode)
                _require(
                    outcome
                    == (truth if label == "full" or mode in ("selector", "service_target") else "review")
                )
                status = window._score(outcome, truth)
                stats[status] += 1
                matrix[mode][label + "_" + status] += 1
            _require(pair[0][1] == pair[1][1] and holmes_io._same_json(pair[0][0], pair[1][0]))
            _require(fields == cart.logs_trial.retained._fields(lines))
            counts.update(cases=1, log_calls=2)
            counts[pair[0][1].state] += 1
    _require(not api.counts.errors and not api.counts.backend_calls)
    return {
        "version": 1,
        "synthetic": True,
        "holmes_commit": cart.capture.upstream.SHA,
        "jq_version": cart.capture.endpoint_controls._VERSION,
        "summary": {"model_calls": 0, "sources": len(cart._CASES), **counts, "arms": totals},
        "by_mode": matrix,
    }


def reproduce(source, logs_source, jq):
    template = cart.capture.queries._templates(source)["jq"]
    api = cart.capture.coach_dispatch._dispatcher(source)
    drive = window.workers.ordered._compile(source, type(api.structured_type(status="success").status))
    logs = cart.logs_trial.pinned._load(logs_source)

    def pool(reverse):
        return window._Pool(drive, reverse=reverse, adopt=False, projections_only=False)

    with cart.capture.table._sandbox(jq, query_tools=True) as folder:
        return experiment(api, logs, folder, template, pool)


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
        parser.exit(2, "Could not verify service assistance.\n")
    print(json.dumps(result["summary"]))


if __name__ == "__main__":
    main()
