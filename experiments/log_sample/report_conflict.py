"""Counterfactual display changes on synthetic frontend reports. Never issue a fresh log request."""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from pathlib import Path

from experiments.log_sample import conflict_cases, report_cases
from experiments.log_sample import report_replay as replay
from experiments.log_sample import report_visibility as visibility
from scripts.log_request_replay import witnesses
from triage import holmes_io, log_pages, retained_requests, trajectory, visible_failures

MODES = ("fixed", "trade", "preserve", "room")


@dataclass(frozen=True, repr=False, slots=True)
class Row:
    page: int
    line: int
    status: int
    identity: tuple
    shape: tuple


def _signature(value, skip):
    return json.dumps({k: v for k, v in value.items() if k != skip}, sort_keys=True, allow_nan=False)


def _completions(raw, rows, lines):
    """Consider locally valid completions on two different authenticated pages.

    This is stricter than identity-based vetoing. Never title a reused ID
    a status disagreement when any other field, including the Pod, differs.
    """
    arguments = {}
    events = log_pages.reviewed_events(raw, trajectory.review(raw), arguments)
    if not events:
        return
    by_call = {r["call"]: i for i, r in enumerate(rows)}
    for event, body, _, _ in log_pages.validated_pages(raw, events, arguments, ("frontend",)):
        call = event["call"]
        if call not in by_call:
            continue
        p = by_call[call]
        params = arguments[call]
        pod = params["pod_name"]
        if body.splitlines() != lines[p]:
            continue
        copies = retained_requests._positions(body, pod)
        for observation in visible_failures.current_page(body, params):
            i = observation.completion_line - 1
            obj = holmes_io.parse_object(lines[p][i].removeprefix(f"{pod}/server: "))
            if type(obj.get("http.resp.status")) is not int:
                continue
            identity = (pod, _signature(obj, "http.resp.status"))
            shape = (pod, _signature(obj, "http.req.id"))
            # Page validation collapses copies. Retain each valid coordinate
            # because two different citation lengths may change affordability.
            for index in copies[obj["http.req.id"], "request complete"]:
                yield Row(p, index, observation.status, identity, shape)


def _targets(events, shown):
    failed = defaultdict(set)
    ok = set()
    for event in events:
        if (event.page, event.line) in shown:
            if event.status >= 500:
                failed[event.identity].add(event.page)
            if event.status == 200:
                ok.add(event.identity)
    return [
        event
        for event in events
        if event.status == 200 and event.identity not in ok and failed.get(event.identity, set()) - {event.page}
    ]


def _render(screen, lines, extra):
    pages = []
    visible = screen.view.first | extra
    for p, page in enumerate(screen.pages):
        values = tuple((i + 1, line) for i, line in enumerate(lines[p]) if (p, i) in visible)
        pages.append(replace(page, rows=values))
    size = replay._size(lines, extra)
    replay._require(size <= replay.CAP and len(extra) <= 2 * replay.TAIL)
    return replace(screen, pages=tuple(pages), view=replace(screen.view, extra=frozenset(extra), size=size))


def select(raw):
    """A single change per screen. No labels or expected answer in the selector."""
    rows, bodies, requests = retained_requests.inspect(raw)
    lines = [body.splitlines() for body in bodies]
    first = frozenset(
        (p, i) for p, group in enumerate(lines) for i in range(max(0, len(group) - 10), len(group))
    )
    slots = frozenset(replay._guide(raw, rows, lines, first))
    view = replay.Display(first, slots, replay._size(lines, slots))
    pages = tuple(
        visibility.Page(
            r["call"], json.dumps(raw["tool_calls"][r["call"] - 1]["result"]["params"], sort_keys=True), ()
        )
        for r in rows
    )
    original = _render(visibility.Screen(raw["result"], pages, view), lines, slots)
    replay._require(len(slots) <= 20 and not first & slots)
    shown = original.view.first | slots
    events = tuple(_completions(raw, rows, lines))
    targets = _targets(events, shown)
    choices = {mode: [] for mode in MODES}
    ordinary = {
        (item.page, i): item.number
        for item in requests
        if item.status == 200 and not item.checkout and item.ms < 180
        for i in item.done
    }
    donors = [row for row in events if (row.page, row.line) in slots and (row.page, row.line) in ordinary]
    for target in targets:
        p, i = point = target.page, target.line
        if len(slots) < 2 * replay.TAIL and (cost := replay._size(lines, slots | {point})) <= replay.CAP:
            choices["room"].append((cost, p, i, -1))
        for donor in donors:
            if donor.page != p or donor.shape != target.shape:
                continue
            old = p, donor.line
            if lines[p].count(lines[p][donor.line]) < 2:
                continue
            next_slots = (slots - {old}) | {point}
            cost = replay._size(lines, next_slots)
            if cost > original.view.size:
                continue
            proposal = (cost, p, i, donor.line)
            choices["trade"].append(proposal)
            if any(ordinary.get(k) == ordinary[old] for k in shown - {old}):
                choices["preserve"].append(proposal)
    screens = {}
    for mode, options in choices.items():
        if not options:
            screens[mode] = original
            continue
        _, p, i, j = min(options)
        screens[mode] = _render(original, lines, (slots - {(p, j)}) | {(p, i)})
    return screens, requests


def _count(stats, mode, screen, original, requests):
    old, new = original.view, screen.view
    before = witnesses(requests, old.first | old.extra)
    after = witnesses(requests, new.first | new.extra)
    replay._require(old.first == new.first)
    delta = new.size - old.size
    if mode != "room":
        replay._require(delta <= 0 and len(new.extra) == len(old.extra))
    else:
        replay._require(old.extra <= new.extra)
    stats["changed"] += int(old != new)
    stats["byte_delta"] += delta
    stats["line_delta"] += len(new.extra) - len(old.extra)
    for kind in before:
        lost = before[kind] - after[kind]
        if mode != "trade" or kind != "completed":
            replay._require(not lost)
        stats["lost_" + kind] += len(lost)


def _pressure(bank):
    same = {mode: Counter() for mode in MODES}
    other = {mode: Counter() for mode in MODES}
    for pair in bank:
        ctrl, _ = select(pair.control)
        conflict, requests = select(pair.conflict)
        replay._require(ctrl["fixed"] == conflict["fixed"])
        call = 2 if pair.reverse else 1
        for mode in MODES:
            stats = (same if pair.same else other)[mode]
            left, right = ctrl[mode], conflict[mode]
            replay._require(left == ctrl["fixed"])
            good = visibility._visible(left)
            replay._require(good and good.call == call and good.lines == (36, 37))
            edited = visibility._visible(right)
            stats["pairs"] += 1
            stats["distinct"] += int(left != right)
            stats["exposed"] += int((1, pair.line - 1) in right.view.extra)
            if pair.same:
                stats["controls_revised"] += 1
                stats["visible_false_edits"] += int(bool(edited))
            else:
                # A shared ID is not adequate evidence for labelling a status clash.
                replay._require(left == right)
            _count(stats, mode, right, conflict["fixed"], requests)
    return {"same": same, "other": other}


def _ordinary(bank):
    counts = {mode: Counter() for mode in MODES}
    for item in bank:
        screens, requests = select(item.raw)
        for mode, screen in screens.items():
            stats = counts[mode]
            edit = visibility._visible(screen)
            stats["cases"] += 1
            stats["revised"] += int(bool(edit) and (edit.call, edit.lines) in item.witness)
            stats["false_edits"] += int(bool(edit) and item.expected is False)
            stats["unsupported_edits"] += int(bool(edit) and item.expected is None)
            stats["wrong_citation"] += int(
                bool(edit) and item.expected is True and (edit.call, edit.lines) not in item.witness
            )
            _count(stats, mode, screen, screens["fixed"], requests)
    return counts


def audit():
    return {
        "version": 1,
        "reports": _ordinary(report_cases.cases()),
        "probes": _ordinary(tuple(visibility._probes())),
        "pressure": _pressure(conflict_cases.pairs()),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    data = audit()
    with args.out.open("x", encoding="utf8", newline="\n") as f:
        json.dump(data, f, sort_keys=True, indent=2)
        f.write("\n")
    print(json.dumps(data["pressure"]["same"]))


if __name__ == "__main__":
    main()
