"""Budget a local receiver probe from the actual visible frontend exchange.

Controlled synthetic comparisons only. This does not install a tool in Holmes,
replay an archive or make cluster/model calls.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from copy import deepcopy
from itertools import permutations
from pathlib import Path

from experiments.business import quote_linked, upstream
from scripts import coach_dispatch, log_window_repro, quote_probe_dispatch
from triage import holmes_io
from triage import quote_inquiry as policy

_ORDERS = {"-".join(order): order for order in permutations(policy.PAGES)}
_ORDERS.update(adaptive=None, combined=("all",))
# Only the grader sees trial names, after observations and actions have been frozen.
_EXPECT = {
    "payment": "unregistered:paymentservice",
    "recommendation": "unregistered:recommendationservice",
    "handler": "method_return",
    "interceptor": "without_method",
    "after": "method_to_dispatch",
    "client": "after_inner_client",
    "ok": None,
}


def _require(ok):
    if not ok:
        raise ValueError("unverified quote inquiry")


def _reader(envelope):
    """Scope to the one freshly verified fourth request in this Go invocation.

    Neither a trace join nor an API for accepting saved envelopes. The
    frontend selector must independently recover the visible identifier.
    """
    starts = []
    for line in envelope["lines"]:
        event = holmes_io.parse_object(line)
        if event["message"] == "request started":
            starts.append(event["http.req.id"])
    _require(len(set(starts)) == len(starts) == 5)
    row = envelope["observation"]

    def read(request, page):
        _require(type(request) is str and request == starts[3])
        _require(type(page) is str and page in (*policy.PAGES, "all"))
        (caller,) = [r["status"] for r in row["rpcs"] if r["method"] == "GetQuote"]
        _require(caller == "Unimplemented" and row["http"] == 500)
        result = {
            "request": request,
            "page": page,
            "bound": True,
            "single": True,
            "tap": row["tap"],
            "caller": caller,
        }
        for key in policy.ALL if page == "all" else policy.PAGES[page]:
            value = row[key]
            if key in ("method_return", "dispatch_return") and value == "":
                value = None
            result[key] = value
        return result

    return read


def _label(note):
    if not policy.located(note):
        return None
    if note["reach"] == "unregistered":
        _require(not note["events"])
        return "unregistered:" + note["registered"]
    # Only these controlled trials have at most one observed boundary.
    (event,) = note["events"]
    return event


def _bytes(session):
    call = session.messages[-2]["tool_calls"][0]["function"]["arguments"]
    reply = session.messages[-1]["content"]
    return len(call.encode()) + len(reply.encode())


def _trace(session, read, order, verify_repeat=False):
    session.frontend()
    visible = deepcopy(session.messages)
    selected = policy.target(visible)
    paid = {}
    steps = []
    if selected is not None:
        for i in range(3):
            if order is None:
                page = policy.propose(selected, paid)
            else:
                page = order[i] if i < len(order) else None
            if page is None:
                break
            _require(page not in paid)
            args = {"request": selected.request, "page": page}
            paid[page] = session.probe(args, read)
            note = policy.evidence(selected, paid)
            _require(note is not None)
            steps.append((page, _label(note), _bytes(session)))
            if policy.located(note):
                break
        if verify_repeat and steps:
            _require(session.probe(args, read, blocked=True) is None)
    _require(session.reads == len(steps) + 1)
    _require(holmes_io._same_json(visible, session.messages[:2]))
    return visible, tuple(steps)


def _score(traces, budget):
    summary = Counter(reads=0, located=0, false=0, fields=0, bytes=0, pending=0, success_reads=0)
    for name, steps in traces.items():
        expected = _EXPECT[name]
        used = steps[:budget]
        label = used[-1][1] if used else None
        if expected is None:
            summary["success_reads"] += len(used)
        elif label is None:
            summary["pending"] += 1
        if label is not None:
            summary["located" if label == expected else "false"] += 1
        summary["reads"] += len(used)
        for page, _, size in used:
            summary["bytes"] += size
            summary["fields"] += len(policy.ALL if page == "all" else policy.PAGES[page])
    return dict(summary)


def measure(api, logs, rows):
    first = None
    trials = {}
    dispatches = Counter(frontend=0, probes=0, blocked=0)
    for name, order in _ORDERS.items():
        traces = {}
        for row in rows:
            session = quote_probe_dispatch.Session(api, logs, row["lines"])
            visible, steps = _trace(session, _reader(row), order, verify_repeat=name == "adaptive")
            case = row["observation"]["case"]
            _require(case in _EXPECT and case not in traces)
            if _EXPECT[case] is not None:
                if first is None:
                    first = visible
                _require(holmes_io._same_json(first, visible))
            traces[case] = steps
            dispatches["frontend"] += 1
            dispatches["probes"] += session.reads - 1
            dispatches["blocked"] += len(session.history) - session.reads
        _require(traces.keys() == _EXPECT.keys())
        trials[name] = [_score(traces, n) for n in range(4)]
        _require(all(not r["false"] and not r["success_reads"] for r in trials[name]))
        _require(trials[name][-1]["located"] == 6)
    _require(not api.counts.errors and not api.counts.backend_calls)
    _require(dispatches["blocked"] == 6)
    return {
        "same_failure_exchange": 6,
        "success_controls": 1,
        "dispatches": dict(dispatches),
        "budgets": [0, 1, 2, 3],
        "strategies": trials,
    }


def _repeat(source, logs_source, frontend, repeats, collector, experiment):
    _require(type(repeats) is int and 1 <= repeats <= 20)
    prior = None
    for _ in range(repeats):
        result = experiment(
            coach_dispatch._dispatcher(source),
            log_window_repro._load(logs_source),
            collector(frontend),
        )
        _require(prior is None or holmes_io._same_json(prior, result))
        prior = result
    return {
        "version": 1,
        "synthetic": True,
        "model_calls": 0,
        "repeats": repeats,
        "holmes_commit": log_window_repro.SHA,
        "revision": upstream.REVISION,
        "per_round": prior,
    }


def run(source, logs_source, frontend, repeats=1):
    return _repeat(source, logs_source, frontend, repeats, quote_linked.capture, measure)


def main(argv=None):
    _main(argv, __doc__, run)


def _main(argv, description, execute):
    parser = argparse.ArgumentParser(description=description, allow_abbrev=False)
    for field in ("source", "logs-source", "frontend", "out"):
        parser.add_argument("--" + field, type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=1)
    args = parser.parse_args(argv)
    try:
        _require(not args.out.exists() and not args.out.is_symlink())
        result = execute(args.source, args.logs_source, args.frontend, args.repeats)
        payload = json.dumps(result, allow_nan=False, sort_keys=True, indent=2)
        with args.out.open("x", encoding="utf8", newline="\n") as handle:
            handle.write(payload + "\n")
    except Exception:  # noqa: BLE001 - do not expose local paths, request IDs or payloads
        parser.exit(2, "Cannot verify local GetQuote probes.\n")
    print(json.dumps(result["per_round"]["dispatches"]))


if __name__ == "__main__":
    main()
