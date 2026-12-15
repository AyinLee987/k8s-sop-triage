"""Localize missing synthetic HTTP evidence without weakening either join.

The top-level client manifest and its task boundaries must be intact. A
missing response is represented by dropping just that receipt, retaining
the operation list (possibly empty) at the correct manifest position.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from triage import http_check, http_links, http_receipts
from triage.http_links import Hop, Request


@dataclass(frozen=True)
class Finding:
    state: str
    recheck: str | None
    requests: tuple[Request, ...] = ()


def _records(tasks, spans, receipts, frontend):
    keys, _, _ = http_links._manifest(tasks)
    if (
        type(receipts) is not list
        or len(receipts) != len(tasks)
        or type(spans) is not list
        or len(spans) > 4096
        or type(frontend) is not list
        or len(frontend) > 4096
    ):
        raise ValueError("unscoped inputs")
    for i, (group, rs) in enumerate(zip(keys, receipts, strict=True)):
        if type(rs) is not list or len(rs) != len(group):
            raise ValueError("missing client operation slots")
        ids = [("trace", group[0][0])]
        for (_, parent), step in zip(group, rs, strict=True):
            if type(step) is not list or len(step) > 4:
                raise ValueError("unscoped response list")
            ids.append(("parent", parent))
            ids.extend(("receipt", http_receipts._key(k)) for k in step)
        yield "task", i, ids
    for i, row in enumerate(spans):
        trace, parent = http_links._identity(row, http_links._SERVER)
        if not http_links._token(row["span_id"]):
            raise ValueError("unscoped span")
        yield "span", i, [("trace", trace), ("parent", parent), ("span", row["span_id"])]
    for i, row in enumerate(frontend):
        if type(row) is not tuple or len(row) != 3 or not http_links._token(row[0]):
            raise ValueError("unscoped frontend reference")
        yield "frontend", i, [("span", row[0]), ("receipt", http_receipts._key(row[1]))]


def _groups(rows):
    # Star edges suffice for each repeated identifier. Never filter a
    # suspect record out just because a different field does not match.
    neighbors = {}
    first = {}
    for kind, index, ids in rows:
        node = kind, index
        neighbors[node] = []
        for field, key in ids:
            old, role = first.setdefault(key, (node, field))
            if role != field:
                raise ValueError("cross-role digest collision")
            if old != node:
                neighbors[node].append(old)
                neighbors[old].append(node)
    while neighbors:
        stack = [next(iter(neighbors))]
        group = {"task": [], "span": [], "frontend": []}
        while stack:
            node = stack.pop()
            if node in neighbors:
                stack.extend(neighbors.pop(node))
                group[node[0]].append(node[1])
        if not group["task"]:
            raise ValueError("evidence has no client owner")
        yield group


def _fewer_spans(client, spans, receipts, logs):
    # Only recommend a refetch if the independent receipts give every
    # observed span its expected parent, path and order. No inferred hop
    # is returned to the investigator.
    hops = [Hop(r["method"], r["route"], r["status"]) for r in client]
    (chain,) = http_receipts.link([hops], [receipts], [(k, h) for _, k, h in logs])
    waiting = {s["span_id"]: s for s in spans}
    if len(waiting) != len(spans):
        return False
    after = 0
    for expected, r in zip(chain, client, strict=True):
        for i, h in zip(expected.indices, expected.server, strict=True):
            span = waiting.pop(logs[i][0], None)
            if span is None:
                continue
            if (
                http_links._server(span) != (r["trace_id"], r["parent_span_id"])
                or Hop(span["method"], span["route"], span["code"]) != h
                or span["start_ns"] < after
            ):
                return False
            after = span["start_ns"] + span["duration_ns"]
    return not waiting


def _short_source(client, spans, receipts, logs):
    # A source with fewer rows is a candidate for re-query, not proof
    # the other sources are correct. Reject duplicates and contradictions.
    flat = [key for step in receipts for key in step]
    by_id = {s: (key, http_receipts._hop(hop)) for s, key, hop in logs}
    if len(by_id) != len(logs) or len({key for _, key, _ in logs}) != len(logs) or len(set(flat)) != len(flat):
        return None
    if len(spans) < len(logs) == len(flat):
        return "spans" if _fewer_spans(client, spans, receipts, logs) else None
    (chain,) = http_links.link([client], spans)
    if len(logs) < len(spans) == len(flat):
        wanted = {}
        for step, keys in zip(chain, receipts, strict=True):
            if len(step.server) != len(keys):
                return None
            for i, k, h in zip(step.indices, keys, step.server, strict=True):
                wanted[spans[i]["span_id"]] = (k, h)
        return "frontend" if by_id.items() <= wanted.items() else None
    if len(flat) < len(spans) == len(logs):
        for step, keys in zip(chain, receipts, strict=True):
            expected = []
            for i, h in zip(step.indices, step.server, strict=True):
                entry = by_id.get(spans[i]["span_id"])
                if entry is None or entry[1] != h:
                    return None
                expected.append(entry[0])
            # The available response list must be an ordered subsequence.
            remaining = iter(expected)
            if any(key not in remaining for key in keys):
                return None
        return "receipts"
    return None


def _review(client, spans, receipts, logs, positions):
    try:
        (chain,) = http_check.verify([client], spans, [receipts], logs)
    except ValueError:
        try:
            source = _short_source(client, spans, receipts, logs)
        except ValueError:
            source = None
        return Finding("gap", source) if source else Finding("unresolved", "independent")
    return Finding(
        "consistent",
        None,
        tuple(replace(step, indices=tuple(positions[i] for i in step.indices)) for step in chain),
    )


def review(tasks, spans, receipts, frontend):
    """Preserve client order and original span positions, never incomplete paths.

    A ValueError stops the whole batch when its scope cannot be established.
    Multiple owners connected by even one key all need independent evidence.
    Agreement cannot exclude a coordinated substitution in both channels.
    """
    result = {}
    for group in _groups(_records(tasks, spans, receipts, frontend)):
        owners = group["task"]
        if len(owners) > 1:
            for owner in owners:
                result[owner] = Finding("conflict", "independent")
            continue
        i = owners[0]
        positions = group["span"]
        result[i] = _review(
            tasks[i],
            [spans[n] for n in positions],
            receipts[i],
            [frontend[n] for n in group["frontend"]],
            positions,
        )
    return tuple(result[i] for i in range(len(tasks)))
