"""Compare editing a broad pending cart lookup with an extra targeted read.

Use only generated log batches and independently fixed jq expressions. The
untouched and targeted arms share the same first two API reads. Prices count
actual assistant arguments and tool reply text, excluding the common log.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from copy import deepcopy
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import cart_service_assist as caller
from scripts import log_table_eval
from scripts import service_window_dispatch as window
from triage import (
    cart_service_assist,
    dispatch_response,
    holmes_io,
    service_assist,
    service_decision,
)

_CASES = ("quote", "read", "convert")
_SIZES = (3, 12)
_ARMS = ("original", "edit", "followup")
_PATH = "/apis/discovery.k8s.io/v1/namespaces/boutique/endpointslices?limit=500"
_PORTS = ",slicePorts:if (.ports == null) then (null) else [.ports[] | {name,protocol,port}] end"


def _require(ok):
    if not ok:
        raise ValueError("unexpected cart projection control")


def _broad(wrapped, edit, *, target=None):
    nested = ",ports:.ports" if wrapped else ""
    expr = (
        '.items[] | {svc:.metadata.labels["kubernetes.io/service-name"],'
        "sliceName:.metadata.name,members:[.endpoints[]? | {addresses,ready:.conditions.ready"
        + nested
        + "}]"
        + (_PORTS if edit and target is None else "")
        + "}"
    )
    if target is not None:
        _require(edit and target in {caller._EXPECTED[case] for case in _CASES})
        expr += (
            ' + (if .metadata.labels["kubernetes.io/service-name"]=="'
            + target
            + '" then {'
            + _PORTS[1:]
            + "} else {} end)"
        )
    return {
        "kind": "endpointslices",
        "namespace": "boutique",
        "field_selector": None,
        "label_selector": None,
        "jq_expr": "[" + expr + "]" if wrapped else expr,
    }


def _batch(name, wrapped, edit, *, target=None):
    args = {"slice": _broad(wrapped, edit, target=target), "service": window.controls._fixed(name, "services")}
    order = window.trial._SIDES[::-1] if wrapped else window.trial._SIDES
    calls = [
        {
            "id": s,
            "type": "function",
            "function": {"name": window.trial._TOOL, "arguments": json.dumps(args[s])},
        }
        for s in order
    ]
    return {"role": "assistant", "tool_calls": calls}


def _world(name, mode, size):
    _require(size in _SIZES)
    fixture = window._snapshot(name, mode)
    extra = [other for other in window.controls._PORTS if other != name][: size - 1]
    objects = [window._snapshot(other, "aligned")["endpointslices"][0][0] for other in extra]
    # A sibling whose port list is absent must not destroy the page.
    del objects[0]["ports"]
    objects.insert(size // 2, fixture["endpointslices"][0][0])
    for i, obj in enumerate(objects, 1):
        obj["endpoints"][0]["addresses"] = [f"192.0.2.{i}"]
    return fixture, objects


def _expected(objects, wrapped, edit, *, target=None):
    rows = []
    for obj in objects:
        members = [
            {"addresses": entry["addresses"], "ready": entry["conditions"].get("ready")}
            for entry in obj["endpoints"]
        ]
        if wrapped:
            for member in members:
                member["ports"] = None
        meta = obj["metadata"]
        row = {
            "svc": meta["labels"]["kubernetes.io/service-name"],
            "sliceName": meta["name"],
            "members": members,
        }
        if edit and (target is None or row["svc"] == target):
            row["slicePorts"] = obj.get("ports")
        rows.append(row)
    return [rows] if wrapped else rows


class _Pool(window._Pool):
    target_only = False

    def _choose(self, initial, expected):
        if not self.messages or expected["tool_calls"][0]["id"] not in window.trial._SIDES:
            return super()._choose(initial, expected)
        result = dispatch_response.prepare_cart(self.messages, initial, target_only=self.target_only)
        _require(result.state == "ready" and len(result.positions) == 1)
        position = next(i for i, q in enumerate(expected["tool_calls"], 1) if q["id"] == "slice")
        _require(result.positions == (position,))
        return super()._choose(result.message if self.adopt else initial, expected)


def _backend(session, fixture, objects, wrapped, edit, target):
    name = session.name
    calls = []

    def backend(label, params):
        calls.append(label)
        if label == "service":
            return window.controls._reply(
                session.folder, session.template, name, "services", fixture["services"], params
            )
        fixed = _broad(wrapped, edit, target=target)
        _require(label == "slice" and holmes_io._same_json(params, window.controls.queries._compact(fixed)))
        text = window.controls.paged.reply(
            session.folder, session.template, fixed, _PATH, [objects], wrapped=wrapped
        )
        _require(
            holmes_io._same_json(
                holmes_io.parse_object(text)["results"], _expected(objects, wrapped, edit, target=target)
            )
        )
        return text

    return backend, calls


def _dispatch(session, fixture, objects, wrapped, edit):
    name = session.name
    original = _batch(name, wrapped, False)
    target = name if getattr(session.pool, "target_only", False) else None
    expected = _batch(name, wrapped, edit, target=target)
    backend, calls = _backend(session, fixture, objects, wrapped, edit, target)
    session.pool.send(session.api, original, expected, session.history, backend)
    _require(sorted(calls) == ["service", "slice"] and len(session.history) == 3)


def _meter(messages, count):
    """Count raw argument strings and visible replies. No chat template, caching or network."""

    def tokens(part):
        args = sum(count(q["function"]["arguments"]) for m in part for q in m.get("tool_calls", []))
        bodies = sum(count(m["content"]) for m in part if m["role"] == "tool")
        return args, bodies

    _require(len(messages) in (5, 7))
    log = sum(tokens(messages[:2]))
    initial_args, initial_replies = tokens(messages[2:5])
    extra_args, extra_replies = tokens(messages[5:])
    shared = log + initial_args + initial_replies
    all_fields = shared + extra_args + extra_replies
    # The automatic continuation uses no model between tool batches. A second
    # policy asks the model to decide if the same additional read is warranted.
    repeated = shared if len(messages) == 7 else 0
    return {
        "log_tokens": log,
        "initial_arguments_tokens": initial_args,
        "initial_replies_tokens": initial_replies,
        "extra_arguments_tokens": extra_args,
        "extra_replies_tokens": extra_replies,
        "service_tokens": all_fields - log,
        "final_context_tokens": all_fields,
        "additional_context_tokens": repeated,
        "with_intermediate_model_tokens": all_fields + repeated,
    }


def _stats(session, summary, truth, count=None):
    outcome = window.trial._outcome(summary)
    row = caller._cost(session)
    row.update(cases=1)
    if count is not None:
        row.update(_meter(session.pool.messages, count))
    row[window._score(outcome, truth)] += 1
    return row


def _study(session, logs, lines, mode, size, wrapped, edit, *, count=None):
    caller._log(session, logs, lines)
    messages = session.pool.messages
    prefix = deepcopy(messages)
    route = cart_service_assist.select(messages)
    _require(route.state == "selected" and len(route.witnesses) == 9)
    name = session.name = route.service
    fixture, objects = _world(name, mode, size)
    _dispatch(session, fixture, objects, wrapped, edit)
    view = service_decision.preview(messages, name, budget=0).summary
    _require(len(view["evidence"]["slice"]) == len(view["evidence"]["service"]) == 1)
    truth = window._truth(mode)
    incomplete = mode in ("aligned", "slice_port")
    _require(window.trial._outcome(view) == ("review" if incomplete and not edit else truth))
    if edit:
        arm = "target" if getattr(session.pool, "target_only", False) else "edit"
        return prefix, {arm: _stats(session, view, truth, count)}
    baseline = _stats(session, view, truth, count)
    # Spend one more read only when the observed Service agrees with the
    # reference and explicitly ready members have no associated port.
    if view["selector"] == "matches" and view["need"] == "slice":

        def send(batch):
            return session.send(batch, fixture, ["slice"])

        check = service_assist.run(messages, name, budget=1, dispatch_batch=send)
        _require(check.state == "checked" and check.offered == 1)
        view = check.summary
    _require(window.trial._outcome(view) == truth)
    _require(len(session.history) == 3 + int(incomplete))
    return prefix, {"original": baseline, "followup": _stats(session, view, truth, count)}


def experiment(api, logs, folder, template, make_pool, *, include_target=False, count=None):
    arms = (*_ARMS, "target") if include_target else _ARMS

    def group():
        return {arm: Counter() for arm in arms}

    scales = {str(n): group() for n in _SIZES}
    totals = group()
    counts = Counter()
    for case in _CASES:
        lines = caller.cart.logs_trial.retained._parse(logs, caller.cart._wire(case), caller.cart.pages._POD)
        for size in _SIZES:
            for mode in caller._MODES:
                for wrapped in (False, True):
                    seen = []
                    for strategy in ("original", "edit", "target") if include_target else ("original", "edit"):
                        edit = strategy != "original"
                        pool = make_pool(bool(counts["cases"] % 2), edit)
                        pool.target_only = strategy == "target"
                        session = window._Session(api, folder, template, pool, None)
                        prefix, rows = _study(session, logs, lines, mode, size, wrapped, edit, count=count)
                        _require(session.name == caller._EXPECTED[case])
                        seen.append(prefix)
                        counts.update(dispatches=len(session.history), log_reads=1)
                        for arm, row in rows.items():
                            scales[str(size)][arm].update(row)
                            totals[arm].update(row)
                    _require(all(holmes_io._same_json(seen[0], item) for item in seen[1:]))
                    counts.update(cases=1)
    _require(not api.counts.errors and not api.counts.backend_calls)
    return {
        "version": 1,
        "synthetic": True,
        "holmes_commit": window.controls.upstream.SHA,
        "jq_version": window.controls.endpoint_controls._VERSION,
        "summary": {"model_calls": 0, **counts, "arms": totals},
        "scales": scales,
    }


def reproduce(source, logs_source, jq, *, include_target=False, tokenizer=None):
    count = log_table_eval.local_tokenizer(tokenizer) if tokenizer else None
    template = window.controls.queries._templates(source)["jq"]
    api = window.controls.coach_dispatch._dispatcher(source)
    drive = window.workers.ordered._compile(source, type(api.structured_type(status="success").status))
    logs = caller.cart.logs_trial.pinned._load(logs_source)

    def pool(reverse, edit):
        return _Pool(drive, reverse=reverse, adopt=edit, projections_only=False)

    with window.controls.table._sandbox(jq, query_tools=True) as folder:
        report = experiment(api, logs, folder, template, pool, include_target=include_target, count=count)
    if count is not None:
        report["tokenizer_sha256"] = log_table_eval.TOKENIZER_SHA
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for key in ("source", "logs-source", "jq", "out"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument(
        "--include-target", action="store_true", help="also project ports only on selected Service rows"
    )
    parser.add_argument(
        "--tokenizer", type=Path, help="pinned DeepSeek tokenizer file for offline payload counts"
    )
    args = parser.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        parser.error("use a fresh output path")
    try:
        result = reproduce(
            args.source, args.logs_source, args.jq, include_target=args.include_target, tokenizer=args.tokenizer
        )
        encoded = json.dumps(result, allow_nan=False, sort_keys=True, indent=2) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as f:
            f.write(encoded)
    except Exception:  # noqa: BLE001 - never emit local paths or upstream errors
        parser.exit(2, "Could not verify the paired cart projections.\n")
    print(json.dumps(result["summary"]))


if __name__ == "__main__":
    main()
