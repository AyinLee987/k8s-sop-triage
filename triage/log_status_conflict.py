"""Locate a narrowly defined status contradiction. Never merge two pages into one request."""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass

from triage import holmes_io, log_pages, retained_requests, trajectory, visible_failures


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


def supplement(raw, rows, source, paid, size):
    """Spend spare capacity on at most one hidden 200 matching an already presented 5xx."""
    if len(paid) >= 2 * source.n or size >= source.cap:
        return None
    if sum(row["service"] == "frontend" for row in rows) < 2:
        return None
    shown = source.first.union(paid)
    events = tuple(_completions(raw, rows, source.lines))
    options = []
    for item in _targets(events, shown):
        point = (item.page, item.line)
        cost = size + source.cost(point) - int(not paid)
        if point not in shown and cost <= source.cap:
            options.append((cost, point, item.identity))
    if not options:
        return None
    size, point, key = min(options)
    other = min(
        (event.page, event.line)
        for event in events
        if event.identity == key
        and event.page != point[0]
        and event.status >= 500
        and (event.page, event.line) in shown
    )
    return point, other, size
