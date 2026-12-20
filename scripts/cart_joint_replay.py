"""Rerun the cart investigation after changing a log lookup and a downstream port projection.

Only fixed synthetic inputs and verified upstream code. A skipped service check
has no command, response or credit for a successful repair.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from copy import deepcopy
from itertools import product
from pathlib import Path

from scripts import cart_recovery_dispatch as lab
from triage import cart_feedback, cart_service_assist, holmes_io, service_decision
from triage.redecision import require

cart, window = lab.cart, lab.window
SOURCES = (*cart._CASES, "masked_mix")
STRATEGIES = ("narrow", "open", "decision")
MODES = lab.control._MODES
TARGETS = lab.control._EXPECTED


def _wire(case):
    if case != "masked_mix":
        return cart._wire(case)
    data = cart._wire("quote").splitlines()
    read = cart._wire("read").splitlines()
    for i in (1, 4, 7):
        index = cart.pages._NOISE + 21 + 2 * i
        data[index] = read[index]
    return "\n".join(data)


def _read(session, logs, lines, action, params):
    """Run the fixed filter and deliver its result through the pinned dispatcher."""
    body, offsets = cart.logs_trial._render(logs, lines, params, action)
    call = {
        "id": "entry" if action == "entry" else "lookup",
        "type": "function",
        "function": {"name": cart_feedback.TOOL, "arguments": json.dumps(params)},
    }
    lab._logs(session, {"role": "assistant", "tool_calls": [call]}, (params, body))
    return offsets


def _configure(session, route, mode, ports):
    """Same route, transport and evidence reader. Only the slice projection differs."""
    if route.state != "selected":
        require(route.state in ("no_pair", "ambiguous") and not route.service)
        return None
    name = session.name = route.service
    batch = lab.control._partial(name)
    if ports:
        full = window._batch(name, window.trial._SIDES)["tool_calls"][1]["function"]
        original = holmes_io.parse_object(batch["tool_calls"][1]["function"]["arguments"])
        actual = holmes_io.parse_object(full["arguments"])
        require(
            actual
            == {
                **original,
                "jq_expr": original["jq_expr"][:-1] + ",ports:[.ports[]? | {name,protocol,port}]}",
            }
        )
        batch["tool_calls"][1]["function"] = full
    session.send(batch, window._snapshot(name, mode), window.trial._SIDES, omit_slice_ports=not ports)
    summary = service_decision.preview(session.pool.messages, name, budget=0).summary
    require(summary["slice_basis"] == 4 and summary["evidence"]["service"][0]["issued"] == 3)
    return window.trial._outcome(summary)


def _run(session, logs, lines, action, mode, ports):
    entry = _read(session, logs, lines, "entry", cart.pages._ARGS)
    messages = session.pool.messages
    plan = cart.logs_trial._freeze(messages)
    shown = _read(session, logs, lines, action, plan[action])
    prefix = deepcopy(messages)
    route = cart_service_assist.select(messages)
    result = _configure(session, route, mode, ports)
    require(holmes_io._same_json(prefix, messages[:4]))
    cost = lab.control._cost(session)
    require(cost["reads"] == (3 if route.service else 1))
    return prefix, entry, shown, route, result, cost


def _witnesses(lines, entry, shown):
    """Reconstruct the association from the source positions, without using the route or the fixture label."""
    start = cart.pages._NOISE + 21
    completions = list(range(start + 1, start + 18, 2))
    require(entry == list(range(cart.pages._NOISE, start)) + completions)
    positions = {source: i for i, source in enumerate(shown, 1)}
    require(len(shown) == len(positions))
    evidence = []
    for i, pos in enumerate(completions):
        row = holmes_io.parse_object(lines[pos].content)
        require(pos in positions and row["message"] == "request complete" and row["http.resp.status"] == 500)
        require(row["http.req.id"] == f"synthetic-{i}" and row["session"] == f"example-{i}")
        if pos - 1 not in positions:
            continue
        error = holmes_io.parse_object(lines[pos - 1].content)
        if error["message"] == "probe" or error["session"] != row["session"]:
            continue
        require(error["message"] == "request error")
        require(all(error[k] == row[k] for k in ("http.req.id", "http.req.method", "http.req.path")))
        (rpc,) = (
            k
            for k, v in cart.pages._ERRORS.items()
            if error["error"].startswith(v + "rpc error: code = Unavailable desc = ")
        )
        name = cart.pages._NAMES[rpc].split(".")[0]
        evidence.append((name, positions[pos - 1], positions[pos]))
    return evidence


def _audit(lines, entry, shown, route, outcome, mode, cost):
    evidence = _witnesses(lines, entry, shown)
    services = {row[0] for row in evidence}
    if len(services) == 1:
        require(route.state == "selected" and route.service in services)
        require(
            [(w.issued, w.error_line, w.completion_line) for w in route.witnesses]
            == [(2, x, y) for _, x, y in evidence]
        )
        require(outcome in ("review", window._truth(mode)))
    else:
        require(route.state == ("ambiguous" if services else "no_pair") and outcome is None)
    return {
        "route": route.state,
        "service": route.service,
        "pairs": len(evidence),
        "outcome": outcome,
        **cost,
    }


def _arms(logs, api, make):
    cases = {}
    initial = None
    for case in SOURCES:
        lines = cart.logs_trial.retained._parse(logs, _wire(case), cart.pages._POD)
        frozen = cart.logs_trial.retained._fields(lines)
        lookups = {}
        for mode, action, ports in product(MODES, STRATEGIES, (False, True)):
            key = case, mode, action, ports
            for reverse in (False, True):
                prefix, entry, shown, route, outcome, cost = _run(
                    make(reverse), logs, lines, action, mode, ports
                )
                if initial is None:
                    initial = prefix[:2]
                require(holmes_io._same_json(initial, prefix[:2]))
                previous, selected = lookups.setdefault(action, (prefix, route))
                require(holmes_io._same_json(previous, prefix) and selected == route)
                row = _audit(lines, entry, shown, route, outcome, mode, cost)
                require(cases.setdefault(key, row) == row)
            require(frozen == cart.logs_trial.retained._fields(lines))
    require(not api.counts.errors and not api.counts.backend_calls)
    return cases


def minimal(values):
    """All sufficient sets with no sufficient proper subset, even for non-monotone responses."""
    require(len(values) == 4 and all(type(v) is bool for v in values))
    arms = ("", "A", "B", "AB")
    solved = [arm for arm, valid in zip(arms, values, strict=True) if valid]
    return [x or "initial" for x in solved if not any(set(y) < set(x) for y in solved)]


def _complete(row, case, mode):
    return (
        case in TARGETS
        and mode != "unknown_ready"
        and row["pairs"] == 9
        and row["service"] == TARGETS[case]
        and row["outcome"] == window._truth(mode)
    )


def summarize(cases):
    require(cases.keys() == set(product(SOURCES, MODES, STRATEGIES, (False, True))))
    totals = {}
    for action, ports in product(STRATEGIES, (False, True)):
        counts = Counter()
        for case, mode in product(SOURCES, MODES):
            row = cases[case, mode, action, ports]
            counts.update({k: row[k] for k in ("reads", "arguments_bytes", "reply_bytes")})
            counts[row["route"]] += 1
            if case in TARGETS:
                require(row["service"] in (None, TARGETS[case]))
                if mode == "unknown_ready":
                    require(row["outcome"] in (None, "review"))
                    counts["ready_unknown_checked" if row["service"] else "ready_unknown_not_reached"] += 1
                elif _complete(row, case, mode):
                    counts[row["outcome"]] += 1
                    counts["complete"] += 1
                else:
                    counts["review" if row["service"] else "not_reached"] += 1
            else:
                counts["subset_only" if row["service"] else "stopped"] += 1
        totals[action + ("_ports" if ports else "_members")] = dict(counts)
    effects = {}
    for method in ("open", "decision"):
        strata = {}
        for case, mode in product(TARGETS, MODES):
            if mode == "unknown_ready":
                continue
            cells = [cases[case, mode, k, b] for b in (False, True) for k in ("narrow", method)]
            success = [_complete(row, case, mode) for row in cells]
            key = "+".join(minimal(success)) or "unresolved"
            strata.setdefault(key, []).append((case, mode))
        effects[method] = strata
    return {
        "holmes_ref": cart.capture.upstream.SHA,
        "jq_version": cart.capture.endpoint_controls._VERSION,
        "schedules": 2,
        "per_schedule": totals,
        "minimal": effects,
        "routing": {
            case: {
                a: [cases[case, "aligned", a, True][k] for k in ("route", "service", "pairs")]
                for a in STRATEGIES
            }
            for case in SOURCES
        },
    }


def reproduce(source, logs_source, jq):
    with lab._environment(source, logs_source, jq) as env:
        return summarize(_arms(*env))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for option in ("source", "logs-source", "jq"):
        parser.add_argument("--" + option, type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(reproduce(args.source, args.logs_source, args.jq), sort_keys=True))
