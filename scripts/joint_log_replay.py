"""Two independent log lookups in a synthetic incident, using pinned Holmes code."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import log_stages_repro as stages
from scripts import log_window_repro as pinned
from triage.log_preview import split_output
from triage.redecision import require

ARMS = ("original", "A", "B", "AB")
START, END = 1000, 3000
TRACE = "1" * 32
PARENT = "2" * 16


@dataclass(frozen=True)
class Entry:
    service: str
    trace_id: str
    span_id: str
    parent_span_id: str
    status: str

    def line(self):
        return json.dumps(vars(self), sort_keys=True)


A = Entry("frontend", TRACE, PARENT, "", "HTTP 500")
B = Entry("checkout", TRACE, "3" * 16, PARENT, "RPC failed")


@dataclass(frozen=True)
class Case:
    prior: tuple[Entry, ...] = ()
    front: tuple[tuple[int, Entry], ...] = ((2500, A),)
    checkout: tuple[tuple[int, Entry], ...] = ((1500, B),)


CASES = {
    "fresh": Case(),
    "have_a": Case(prior=(A,)),
    "have_b": Case(prior=(B,)),
    "both_known": Case(prior=(A, B)),
    "other_trace": Case(checkout=((1500, Entry("checkout", "4" * 32, B.span_id, PARENT, B.status)),)),
    "other_parent": Case(checkout=((1500, Entry("checkout", TRACE, B.span_id, "5" * 16, B.status)),)),
    "outside": Case(checkout=((START - 1, B),)),
    "at_edges": Case(front=((END, A),), checkout=((START, B),)),
    "ambiguous": Case(checkout=((1500, B), (1600, Entry("checkout", TRACE, "6" * 16, PARENT, B.status)))),
}


def links(entries):
    """No arm, time argument, tool or source identifier is available here."""
    parents = {e for e in entries if e.service == "frontend" and e.status == "HTTP 500"}
    children = {e for e in entries if e.service == "checkout" and e.status == "RPC failed"}
    return {
        (a.trace_id, a.span_id, b.span_id)
        for a in parents
        for b in children
        if a.trace_id == b.trace_id and a.span_id == b.parent_span_id and a.span_id != b.span_id
    }


def read(api, pod, rows, mode):
    payload = "\n".join(f"[{pod}/server] {pinned._at(ms)} {e.line()}" for ms, e in rows)

    def fetch(_params, previous):
        return api._parse_kubectl_logs(None, "" if previous else payload)

    params = {"namespace": "boutique", "pod_name": pod, "end_time": pinned._at(END), "limit": 50}
    if mode != "omitted":
        params["start_time"] = {"fixed": pinned._at(START), "bad": "null", "empty": None}[mode]
    # Only the source of log lines, the footer clock and expected exception logging are simulated.
    with (
        patch.dict(api.fetch_pod_logs.__globals__, logging=SimpleNamespace(exception=lambda *_: None)),
        patch.dict(api.add_metadata.__globals__, datetime=stages._Clock),
    ):
        result = api.fetch_pod_logs(
            SimpleNamespace(_fetch_kubectl_logs=fetch), api.FetchPodLogsParams(**params)
        )
    if result.status == "error":
        require(
            result.error == "Error fetching logs: Unknown string format: null"
            and not getattr(result, "data", None)
        )
        return "error", ()
    require(result.status in ("success", "no_data"))
    if result.status == "no_data":
        require(not any(e.line() in result.data for _, e in rows))
        return result.status, ()
    body, _ = split_output(result.data)
    shown = tuple(Entry(**json.loads(line)) for line in body.splitlines())
    require(shown and set(shown) <= {e for _, e in rows})
    return result.status, shown


def trial(api, case, arm):
    require(arm in ARMS)
    status_a, first = read(api, "frontend-demo", case.front, "fixed" if "A" in arm else "bad")
    status_b, second = read(api, "checkout-demo", case.checkout, "fixed" if "B" in arm else "bad")
    rows = set(case.prior).union(first, second)
    return {
        "status": [status_a, status_b],
        "new_lines": len(rows - set(case.prior)),
        "links": len(links(rows)),
    }


def collect(source):
    api = pinned._load(source)
    controls = {}
    for mode in ("bad", "empty", "omitted", "fixed"):
        status, lines = read(api, "checkout-demo", CASES["outside"].checkout, mode)
        controls[mode] = {"status": status, "returned_older_event": B in lines}
    results = {name: {arm: trial(api, case, arm) for arm in ARMS} for name, case in CASES.items()}
    for name, case in reversed(CASES.items()):
        for arm in reversed(ARMS):
            require(results[name][arm] == trial(api, case, arm))
    return {"controls": controls, "cases": results}


def minimal(rows):
    """Inclusion-minimal arms with just one matching pair, regardless of query success."""
    changes = {"original": frozenset(), "A": frozenset("A"), "B": frozenset("B"), "AB": frozenset("AB")}
    solved = [arm for arm in ARMS if rows[arm]["links"] == 1]
    return [arm for arm in solved if not any(changes[other] < changes[arm] for other in solved)]


def summary(report):
    return {
        "controls": report["controls"],
        "arms": ARMS,
        "minimal_unique": {name: minimal(rows) for name, rows in report["cases"].items()},
        "links": {name: [rows[arm]["links"] for arm in ARMS] for name, rows in report["cases"].items()},
        "new_lines": {
            name: [rows[arm]["new_lines"] for arm in ARMS] for name, rows in report["cases"].items()
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--full", action="store_true")
    args = parser.parse_args()
    report = collect(args.source)
    print(json.dumps(report if args.full else summary(report), ensure_ascii=False))
