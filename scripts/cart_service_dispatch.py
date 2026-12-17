"""From one untagged synthetic log page to fixed Service checks, offline with pinned Holmes and jq."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from copy import deepcopy
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import cart_decision_dispatch as logs_trial
from scripts import cart_exclusion_repro as pages
from scripts import cart_replan_capture as capture
from scripts import service_pair_controls as controls
from triage import (
    cart_decision,
    cart_service_check,
    coach_feedback,
    holmes_io,
    turn_replay,
)

_CASES = (*capture._SOURCES, "read", "mixed")
_MODES = ("aligned", "selector", "port")
_BUDGETS = (1, 3)
_MIXED = ("convert", "read", "quote") * 3
_PORT = {"cartservice": 7070, "shippingservice": 50051, "currencyservice": 7000}
_TOOL = "kubernetes_jq_query"


def _require(ok):
    if not ok:
        raise ValueError("inconsistent synthetic Service dispatch")


def _wire(case):
    if case in capture._SOURCES:
        return capture._wire(case)
    _require(case in ("read", "mixed"))
    lines = pages._wire("quote").splitlines()
    for i, kind in enumerate(_MIXED if case == "mixed" else ("read",) * 9):
        pos = pages._NOISE + 21 + 2 * i
        text = lines[pos]
        _require(text.count(pages._ERRORS["quote"]) == 1)
        text = text.replace(pages._ERRORS["quote"], pages._ERRORS[kind])
        if kind == "read":
            text = text.replace("desc = synthetic reason", "desc = ping failed")
        lines[pos] = text
    return "\n".join(lines)


def _reference(case, batch, initial, shown):
    """Check all nine original positions and every later citation, independently of the planner."""
    first = pages._NOISE + 21
    done = list(range(first + 1, first + 18, 2))
    _require(initial == list(range(pages._NOISE, first)) + done)
    _require(shown == (done if case == "probes" else list(range(first, first + 18))))
    expected = {k: [] for k in logs_trial._STATES}
    names = []
    kind = {"word_in_description": "quote", "health_in_description": "convert", "conflict": "quote"}.get(
        case, case
    )
    for i, pos in enumerate(done):
        location = {"issued": 1, "line": i + 22}
        row = holmes_io.parse_object(batch[pos].content)
        _require(row["message"] == "request complete" and row["http.resp.status"] == 500)
        _require(row["http.req.id"] == f"synthetic-{i}" and row["session"] == f"example-{i}")
        if case == "probes":
            expected["unresolved"].append(location)
            continue
        prior = holmes_io.parse_object(batch[pos - 1].content)
        source = _MIXED[i] if case == "mixed" else kind
        _require(prior["message"] == "request error" and prior["http.req.id"] == row["http.req.id"])
        _require(prior["error"].startswith(pages._ERRORS[source] + "rpc error: code = Unavailable desc = "))
        _require((prior["session"] != row["session"]) == (case == "conflict"))
        if case == "conflict":
            expected["conflict"].append(location)
            continue
        rpc = pages._NAMES[source]
        names.append(rpc.split(".")[0])
        expected["recovered"].append(
            {
                **location,
                "later": {
                    "issued": 2,
                    "turn": 2,
                    "visible_from": 3,
                    "error_line": 2 * i + 1,
                    "completion_line": 2 * i + 2,
                    "rpc": rpc,
                    "code": "Unavailable",
                },
            }
        )
    # Counter preserves first occurrence for equal counts.
    return expected, Counter(names).most_common()


def _expected_row(name, mode):
    number = _PORT[name]
    return {
        "name": name,
        "selector": {"app": "paymentservice" if mode == "selector" else name},
        "ports": [
            {"name": "grpc", "protocol": "TCP", "port": number, "targetPort": number + int(mode == "port")}
        ],
    }


def _dispatch(api, folder, template, name, mode, receipts):
    fixed = controls._fixed(name, "services")
    objects = controls._fixtures(name, "aligned" if mode == "port" else mode)["services"]
    if mode == "port":
        # All three public ports already equal targetPort. Assigning port again is a no-op.
        objects[0][0]["spec"]["ports"][0]["targetPort"] += 1

    def output(params):
        return controls._reply(folder, template, name, "services", objects, params)

    before = deepcopy(receipts)
    req, reply, saved = capture.paged_query_controls.dispatch(
        api, fixed, output, history=receipts, call_id=name
    )
    _require(holmes_io._same_json(before, receipts) and coach_feedback.bound(req, reply, saved))
    _require(req["id"] == name and req["function"]["name"] == _TOOL)
    _require(holmes_io._same_json(holmes_io.parse_object(req["function"]["arguments"]), fixed))
    state, body = turn_replay.visible_body(fixed, reply, _TOOL)
    _require(state == "verified")
    data = holmes_io.parse_object(body)
    _require(holmes_io._same_json(data["results"], [_expected_row(name, mode)]))
    return req, reply


def _check(summary, reference, ranked, budget, mode=None):
    expected = {
        "logs": {k: len(v) for k, v in reference.items()},
        "receiver": "unknown",
        "method_entry": "unknown",
        "groups": [],
    }
    for i, (name, n) in enumerate(ranked):
        witnesses = [r for r in reference["recovered"] if r["later"]["rpc"].split(".")[0] == name]
        item = {"service": name, "pairs": n, "witnesses": witnesses, "prior": []}
        if i >= budget or mode is None:
            item["state"] = "pending" if i >= budget else "selected"
        else:
            item.update(
                state="checked",
                observation={"issued": 3 + i, "turn": 3, "visible_from": 4},
                selected_app="paymentservice" if mode == "selector" else name,
                selector="different" if mode == "selector" else "matches",
                ports="different" if mode == "port" else "matches",
            )
        expected["groups"].append(item)
    _require(holmes_io._same_json(summary, expected))


def _branch(api, folder, template, evidence, receipts, reference, ranked, budget, mode):
    history, extra = evidence
    before = deepcopy(evidence)
    limits = {"log_budget": 1, "service_budget": budget}
    plan = cart_service_check.preview(history, extra, **limits)
    _require(plan is not None and holmes_io._same_json(before, evidence))
    _check(plan.summary, reference, ranked, budget)
    selected = [name for name, _ in ranked[:budget]]
    fixed = [{"name": _TOOL, "arguments": controls._fixed(name, "services")} for name in selected]
    _require(holmes_io._same_json(list(plan.queries), fixed))
    # One parallel batch: every call sees exactly the same two previous receipts.
    pairs = [_dispatch(api, folder, template, name, mode, deepcopy(receipts)) for name in selected]
    for replies in (pairs, pairs[::-1]) if len(pairs) > 1 else (pairs,):
        followup = (
            [{"role": "assistant", "tool_calls": [q for q, _ in pairs]}, *[r for _, r in replies]]
            if pairs
            else []
        )
        frozen = deepcopy(followup)
        result = cart_service_check.link(history, extra, followup, **limits)
        _require(holmes_io._same_json(frozen, followup) and holmes_io._same_json(before, evidence))
        _require(result is not None)
        _check(result, reference, ranked, budget, mode)
    checked = sum(n for _, n in ranked[:budget])
    return {
        "service_reads": len(pairs),
        "pending_services": len(ranked) - len(pairs),
        "checked_pairs": checked,
        "pending_pairs": sum(n for _, n in ranked[budget:]),
        "selector_differences": len(pairs) if mode == "selector" else 0,
        "port_differences": len(pairs) if mode == "port" else 0,
    }


def experiment(api, logs, folder, template):
    first = None
    totals = {str(n): Counter() for n in _BUDGETS}
    cases = {}
    for case in _CASES:
        batch = capture.retained._parse(logs, _wire(case), pages._POD)
        history, receipt, initial = logs_trial._dispatch(api, logs, batch, "entry", dict(pages._ARGS), [])
        query = logs_trial._freeze(history)["decision"]
        if first is None:
            first = deepcopy([history, query])
        _require(holmes_io._same_json([history, query], first))
        extra, later, shown = logs_trial._dispatch(api, logs, batch, "decision", query, [deepcopy(receipt)])
        reference, ranked = _reference(case, batch, initial, shown)
        _require(holmes_io._same_json(reference, cart_decision.link(history, extra, budget=1)))
        counts = {key: len(values) for key, values in reference.items()}
        runs = {}
        for mode in _MODES:
            runs[mode] = {}
            for budget in _BUDGETS:
                stats = _branch(
                    api, folder, template, [history, extra], [receipt, later], reference, ranked, budget, mode
                )
                runs[mode][str(budget)] = stats
                totals[str(budget)].update({**stats, **counts})
        cases[case] = {**counts, "services": [name for name, _ in ranked], "runs": runs}
    _require(not api.counts.errors and not api.counts.backend_calls)
    return {
        "version": 1,
        "synthetic": True,
        "holmes_commit": capture.upstream.SHA,
        "jq_version": capture.endpoint_controls._VERSION,
        "summary": {
            "same_initial_response": len(cases),
            "worlds": len(cases) * len(_MODES),
            "log_reads": len(cases) * 2,
            "service_reads": sum(s["service_reads"] for s in totals.values()),
            "model_calls": 0,
            "by_service_budget": {k: dict(v) for k, v in totals.items()},
        },
        "cases": cases,
    }


def reproduce(source, logs_source, jq):
    template = capture.queries._templates(source)["jq"]
    api = capture.coach_dispatch._dispatcher(source)
    logs = capture.pinned._load(logs_source)
    with capture.table._sandbox(jq, query_tools=True) as folder:
        return experiment(api, logs, folder, template)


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
        with args.out.open("x", encoding="utf8", newline="\n") as file:
            file.write(encoded)
    except Exception:  # noqa: BLE001 - never leak local paths or upstream errors
        parser.exit(2, "Could not verify synthetic cart Service dispatch.\n")
    print(json.dumps(result["summary"]))


if __name__ == "__main__":
    main()
