"""Link projected OTLP server spans to a pinned FastHttpUser task by client parent.

Only for the loopback journey protocol. Require a complete, trusted client
manifest and matching span export. No cookie, session, relative proximity,
report order or presumed cart state participates in a join.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_CLIENT = {"trace_id", "parent_span_id", "method", "route", "status", "ms", "error"}
_SERVER = (_CLIENT - {"ms", "error"}) | {"span_id", "duration_ns", "start_ns", "service", "kind", "code"}
_PRODUCT = ("GET", "/product")
_VIEW = ("GET", "/cart")
_ADD = ("POST", "/cart")
_ORDER = ("POST", "/cart/checkout")
_LAYOUTS = [(_VIEW,), (_PRODUCT, _ADD), (_PRODUCT, _ADD, _ORDER)]


def _token(value):
    return type(value) is str and re.fullmatch("[a-f0-9]{64}", value) and value != "0" * 64


def _identity(row, fields):
    if type(row) is not dict or row.keys() != fields:
        raise ValueError("unexpected or conflicting trace fields")
    trace, parent = row["trace_id"], row["parent_span_id"]
    if not _token(trace) or not _token(parent) or trace == parent:
        raise ValueError("invalid trace or parent")
    return trace, parent


def _client(rows):
    if type(rows) is not list or not 1 <= len(rows) <= 3:
        raise ValueError("unexpected task length")
    keys = []
    for r in rows:
        key = _identity(r, _CLIENT)
        if (
            type(r["status"]) is not int
            or r["status"] not in (200, 500)
            or r["error"] is not (r["status"] == 500)
            or type(r["ms"]) not in (float, int)
            or not 0 <= r["ms"] < 30_000
        ):
            raise ValueError("invalid Locust result")
        keys.append(key)
    if (
        tuple((r["method"], r["route"]) for r in rows) not in _LAYOUTS
        or len(set(keys)) != len(keys)
        or len({key[0] for key in keys}) != 1
    ):
        raise ValueError("unexpected task shape or repeated client parent")
    return keys


def _server(row):
    key = _identity(row, _SERVER)
    if (
        row["service"] != "frontend"
        or row["kind"] != "server"
        or not _token(row["span_id"])
        or type(row["code"]) is not int
        or row["code"] not in (200, 302, 500)
        or row["status"] != ("error" if row["code"] == 500 else "unset")
        or type(row["start_ns"]) is not int
        or type(row["duration_ns"]) is not int
        or not 0 <= row["duration_ns"] < 30 * 10**9
        or not 0 < row["start_ns"] <= 2**63 - 1 - row["duration_ns"]
    ):
        raise ValueError("invalid projected HTTP span")
    return key


@dataclass(frozen=True)
class Hop:
    method: str
    route: str
    status: int


@dataclass(frozen=True)
class Request:
    client: Hop
    server: tuple[Hop, ...]
    # Positions refer to the caller's private projection. Keep IDs out of reports.
    indices: tuple[int, ...]

    @property
    def failure(self):
        if self.client.status != 500:
            return None
        if len(self.server) == 2:
            return "redirect_get"
        if self.client.route == "/cart":
            return "direct_get" if self.client.method == "GET" else "direct_post"
        return "checkout" if self.client.route == "/cart/checkout" else "product"


def _chain(client, indices, spans, after):
    expected = Hop(client["method"], client["route"], client["status"])
    if (expected.method, expected.route) == _ADD and len(indices) == 2:
        # Both spans are children of the same remote client parent, not
        # children of one another. Do not sort by arrival or timestamp.
        indices = sorted(indices, key=lambda i: spans[i]["method"] != "POST")
        wanted = (Hop(*_ADD, 302), Hop(*_VIEW, expected.status))
    else:
        if (expected.method, expected.route) == _ADD and expected.status != 500:
            raise ValueError("successful add lacks its redirect")
        wanted = (expected,)
    hops = tuple(Hop(spans[i]["method"], spans[i]["route"], spans[i]["code"]) for i in indices)
    if hops != wanted:
        raise ValueError("missing or ambiguous HTTP path")
    for i in indices:
        row = spans[i]
        if row["start_ns"] < after:
            raise ValueError("overlapping or inverted task on the same frontend")
        after = row["start_ns"] + row["duration_ns"]
    return Request(expected, hops, tuple(indices)), after


def _manifest(tasks):
    if type(tasks) is not list or not 1 <= len(tasks) <= 512:
        raise ValueError("invalid lab batch")
    keys = [_client(rows) for rows in tasks]
    traces = {k[0][0] for k in keys}
    if len(traces) != len(tasks):
        raise ValueError("reused task identifier")
    matched = {key: [] for group in keys for key in group}
    used = traces | {parent for _, parent in matched}
    if len(used) != len(traces) + len(matched):
        raise ValueError("reused parent or conflicting digest")
    return keys, matched, used


def link(tasks, spans):
    """Return a tuple of requests for each task, preserving only client order.

    A single synthetic frontend provides the clock. Times can veto a
    contradictory serial path but cannot add a missing edge.
    """
    if type(spans) is not list or len(spans) > 4096:
        raise ValueError("invalid lab batch")
    keys, matched, used = _manifest(tasks)
    for i, row in enumerate(spans):
        key = _server(row)
        if key not in matched or row["span_id"] in used:
            raise ValueError("unclaimed or duplicate span")
        used.add(row["span_id"])
        matched[key].append(i)
    result = []
    for rows, group in zip(tasks, keys, strict=True):
        after = 0
        checked = []
        for client, key in zip(rows, group, strict=True):
            req, after = _chain(client, matched[key], spans, after)
            checked.append(req)
        result.append(tuple(checked))
    return tuple(result)
