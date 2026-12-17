"""Capture every branch of a fixed two-read cart investigation with pinned Holmes, offline."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from contextlib import nullcontext
from copy import deepcopy
from itertools import product
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import cart_exclusion_repro as pages
from scripts import cart_exclusion_retry_repro as controls
from scripts import (
    cart_retry_dispatch,
    coach_dispatch,
    endpoint_controls,
    paged_query_controls,
    service_pair_controls,
)
from scripts import log_arguments_repro as upstream
from scripts import log_retained_repro as retained
from scripts import log_window_repro as pinned
from scripts import query_argument_controls as queries
from scripts import table_selector_controls as table
from triage import cart_feedback, holmes_io, turn_replay

_LOGS = {
    "entry": {},
    "narrow": {"exclude_filter": controls._NARROW},
    "open": {"exclude_filter": None},
    "limit": {"limit": 120},
}
_SERVICES = ("shippingservice", "currencyservice")
_ACTIONS = ("narrow", "open", "limit", *_SERVICES)
_SOURCES = ("quote", "convert", "word_in_description", "health_in_description", "probes", "conflict")


def _require(ok):
    if not ok:
        raise ValueError("inconsistent cart investigation")


def _wire(case):
    _require(case in _SOURCES)
    wire = cart_retry_dispatch._source(case)
    if case == "health_in_description":
        # Cross the second residual filter with the second RPC. Both RPCs
        # then have one recoverable and one still-filtered variant.
        _require(wire.count(pages._ERRORS["quote"]) == 9)
        wire = wire.replace(pages._ERRORS["quote"], pages._ERRORS["convert"])
    return wire


def _log(api, logs, batch, action, history):
    args = {**pages._ARGS, **_LOGS[action]}
    hits = []
    fields = retained._fields(batch)

    def fetch(params):
        _require(holmes_io._same_json(params.model_dump(), args))
        rows, body, _ = pages._render(logs, batch, args)
        hits.append(body)
        _require(len(rows) in (30, 39))
        return api.structured_type(status="success", params=args, data=body, return_code=0)

    tool = api.invoke.__self__.tool_executor.get_tool_by_name(cart_feedback.TOOL)
    fn = {"name": cart_feedback.TOOL, "arguments": json.dumps(args)}
    req = {"id": action, "function": fn}
    span = SimpleNamespace(start_span=lambda **kw: nullcontext(SimpleNamespace(log=upstream._ignore)))
    with patch.object(tool._toolset, "fetch_pod_logs", fetch):
        call = api.invoke(coach_dispatch._worker(req), history, trace_span=span)
    receipt = deepcopy(call.to_client_dict())
    reply = deepcopy(call.to_llm_message())
    state, body = turn_replay.visible_body(args, reply, cart_feedback.TOOL)
    _require(state == "verified" and receipt["result"]["status"] == "success")
    _require(hits == [body] and body == receipt["result"]["data"] and retained._fields(batch) == fields)
    page = {"request": req, "reply": reply}
    if action == "entry":
        kind, page["tagged"] = cart_feedback.trial(req, call, retry=True)
        _require(kind == "ping")
    return page, receipt


def _service(api, folder, template, action, mode, history):
    kind = "services"
    fixed = service_pair_controls._fixed(action, kind)
    pages = service_pair_controls._fixtures(action, mode)[kind]

    def output(params):
        return service_pair_controls._reply(folder, template, action, kind, pages, params)

    req, reply, receipt = paged_query_controls.dispatch(api, fixed, output, history=history, call_id=action)
    return {"request": req, "reply": reply}, receipt


def _tree(observe):
    """Share an identical prefix, but dispatch each continuation with all earlier receipts."""
    tape = {}

    def visit(action, history, remaining):
        before = deepcopy(history)
        page, receipt = observe(action, history)
        _require(holmes_io._same_json(before, history))
        _require(receipt["tool_call_id"] == action)
        # A single replay page can stand for either query order only if the
        # actual serialized messages agree for every legal predecessor.
        _require(holmes_io._same_json(tape.setdefault(action, page), page))
        if len(history) < 2:
            for other in remaining:
                visit(other, [*history, receipt], tuple(a for a in remaining if a != other))

    visit("entry", [], _ACTIONS)
    return tape


def reproduce(source, logs_source, jq):
    template = queries._templates(source)["jq"]
    api = coach_dispatch._dispatcher(source)
    logs = pinned._load(logs_source)
    counts = Counter()
    tapes = []
    with table._sandbox(jq, query_tools=True) as folder:
        for case in _SOURCES:
            batch = retained._parse(logs, _wire(case), pages._POD)
            for modes in product(("aligned", "selector"), repeat=2):
                variants = dict(zip(_SERVICES, modes, strict=True))

                def observe(action, history, *, batch=batch, variants=variants):
                    if action in _LOGS:
                        counts["log_reads"] += 1
                        return _log(api, logs, batch, action, history)
                    counts["service_reads"] += 1
                    return _service(api, folder, template, action, variants[action], history)

                tape = _tree(observe)
                tapes.append({"source": case, "modes": variants, "pages": tape})
    _require(not api.counts.errors and not api.counts.backend_calls)
    distinct = {
        key: len({json.dumps(t["pages"][key], sort_keys=True) for t in tapes}) for key in ("entry", *_ACTIONS)
    }
    _require(list(distinct.values()) == [1, 4, 6, 1, 2, 2])
    _require(len(tapes) == 24 and counts == {"log_reads": 384, "service_reads": 240})
    return {
        "version": 1,
        "synthetic": True,
        "holmes_commit": upstream.SHA,
        "jq_version": endpoint_controls._VERSION,
        "summary": {
            "worlds": len(tapes),
            "two_step_paths": len(tapes) * len(_ACTIONS) * (len(_ACTIONS) - 1),
            **counts,
            "distinct": distinct,
            "model_calls": 0,
        },
        "tapes": tapes,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("source", "jq", "out"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--logs-source", type=Path)
    args = parser.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        parser.error("use a fresh output path")
    try:
        result = reproduce(args.source, args.logs_source or args.source, args.jq)
        encoded = json.dumps(result, allow_nan=False, sort_keys=True, indent=2) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as handle:
            handle.write(encoded)
    except Exception:  # noqa: BLE001 - no upstream paths or messages in the CLI
        parser.exit(2, "Could not verify synthetic cart branches.\n")
    print(json.dumps(result["summary"]))


if __name__ == "__main__":
    main()
