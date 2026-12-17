"""Losslessly group quote observations within one active, trusted batch.

The collector must establish the scope. Request IDs never bind records across
captures. Group and member numbers refer only to the received grouped reply.
"""

from __future__ import annotations

from triage import quote_inquiry, visible_failures


def _require(ok):
    if not ok:
        raise ValueError("invalid quote batch")


def _record(obj):
    return type(obj) is dict and all(type(k) is str for k in obj)


def _checked(requests, payload, *, grouped):
    _require(type(requests) is list and 1 <= len(requests) <= 64)
    _require(all(type(r) is str and visible_failures._ID.fullmatch(r) for r in requests))
    remaining = set(requests)
    _require(len(remaining) == len(requests))
    _require(_record(payload) and payload.keys() == {"rows"})
    rows = payload["rows"]
    _require(type(rows) is list and 1 <= len(rows) <= len(requests))
    for row in rows:
        _require(_record(row))
        fields = row.copy()
        members = fields.pop("requests", None) if grouped else [fields.pop("request", None)]
        _require(type(members) is list and 1 <= len(members) <= len(remaining))
        _require("request" not in fields and type(fields.get("page")) is str)
        for request in members:
            _require(type(request) is str and request in remaining)
            remaining.remove(request)
            # The wire format has no source coordinates. Only the ID is used
            # by observations. Never fabricate frontend citations here.
            target = quote_inquiry.Target(request, 0, 0)
            reply = {"request": request, **fields}
            _require(quote_inquiry.observations(target, {"all": reply}) is not None)
        # All fields are now validated scalars with strict types per field.
        yield frozenset(fields.items()), fields, members
    _require(not remaining)


def pack(requests, result):
    """Preserve first occurrence of each complete observation and member order."""
    groups = {}
    for key, fields, members in _checked(requests, result, grouped=False):
        group = groups.setdefault(key, {"requests": [], **fields})
        group["requests"].extend(members)
    return {"rows": list(groups.values())}


def unpack(requests, grouped):
    """Expand in request order and cite one-based positions in the received reply."""
    seen = set()
    rows, refs = {}, {}
    for number, (key, fields, members) in enumerate(_checked(requests, grouped, grouped=True), 1):
        _require(key not in seen)
        seen.add(key)
        for position, request in enumerate(members, 1):
            rows[request] = {"request": request, **fields}
            refs[request] = (number, position)
    return {"rows": [rows[r] for r in requests]}, refs
