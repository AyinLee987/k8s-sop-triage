"""Resolve requested EndpointSlice port attributes by their actual projection paths.

The old numerical-port measure is useful for comparison but cannot attest
transport, name, application protocol, or availability of the entire object.
"""

from __future__ import annotations

from dataclasses import replace

from triage import endpoint_binding as binding
from triage import endpoint_query as jq
from triage import holmes_io

_NAMES = {"port": "port_number", "name": "port_name", "protocol": "protocol", "appProtocol": "app_protocol"}
_ORDER = ("addresses", "port_record", *_NAMES.values())


def _requested(mode, fields):
    if mode == "plain":
        return {"port_record"}
    if fields:
        return {_NAMES[path[1:]] for path in fields.values()}
    # The formatted .port projection still asks about port numbers. A reply
    # containing only strings cannot certify them.
    return {"port_number"}


def targets(shape, broad):
    keys = {"addresses"} if "addresses" in broad else set()
    if shape.port_key:
        mode, _, fields = jq._port_query(shape.endpoint_fields[shape.port_key])
        keys.update(_requested(mode, fields))
    if shape.slice_key:
        keys.update(_requested(shape.slice_access, shape.slice_fields))
    jq._require(bool(keys) and bool(keys - {"addresses"}) == ("ports" in broad))
    return tuple(k for k in _ORDER if k in keys)


def _records(shape, row):
    values = row[shape.slice_key]
    jq._require(isinstance(values, list) and values)
    records = []
    for item in values:
        if shape.slice_number == ".":
            record = {"port": item}
        elif shape.slice_access == "plain":
            jq._require(isinstance(item, dict))
            record = item
        else:
            fields = shape.slice_fields
            jq._require(fields and isinstance(item, dict) and item.keys() == fields.keys())
            record = {}
            for k, path in fields.items():
                jq._require(holmes_io._same_json(record.setdefault(path[1:], item[k]), item[k]))
        # A null number does not invalidate a protocol on the same item.
        # Reject malformed scalars, including a boolean posing as an integer.
        for key in _NAMES:
            value = record.get(key)
            if value is not None:
                jq._require(
                    (type(value) is int and 1 <= value <= 65535) if key == "port" else type(value) is str
                )
        records.append(record)
    return records


def _available(records, raw):
    result = {"port_record"} if raw and all(any(k in item for k in _NAMES) for item in records) else set()
    for source, field in _NAMES.items():
        if source == "port":
            valid = all(type(item.get(source)) is int for item in records)
        elif source == "protocol":
            valid = all(item.get(source) in ("TCP", "UDP", "SCTP") for item in records)
        else:
            valid = all(type(item.get(source)) is str and item[source].strip() for item in records)
        if valid:
            result.add(field)
    return result


def _projected(shape, rows):
    jq._require(shape.slice_key)
    records = [item for row in rows for item in _records(shape, row)]
    jq._require(records)
    return _available(records, shape.slice_access == "plain")


def _bound(shape, rows):
    """Same verified binding, no positional join between independent lists."""
    access, number, fields = jq._port_query(shape.endpoint_fields[shape.port_key])
    nested = replace(
        shape, slice_key=shape.port_key, slice_access=access, slice_number=number, slice_fields=fields
    )
    copies = []
    for row in rows:
        members = row[shape.endpoint_key]
        jq._require(isinstance(members, list) and members)
        jq._require(all(isinstance(m, dict) and m.keys() == shape.endpoint_fields.keys() for m in members))
        first = members[0]
        jq._require(all(holmes_io._same_json(m[shape.port_key], first[shape.port_key]) for m in members))
        if shape.slice_key:
            # Both projected lists come from this same original slice and
            # must agree wherever paths overlap.
            parent, child = _records(shape, row), _records(nested, first)
            jq._require(len(parent) == len(child))
            for a, b in zip(parent, child, strict=True):
                if access == shape.slice_access == "plain":
                    jq._require(holmes_io._same_json(a, b))
                for key in _NAMES:
                    if (key in a or shape.slice_access == "plain") and (key in b or access == "plain"):
                        jq._require(holmes_io._same_json(a.get(key), b.get(key)))
        copies.append(first)
    child = _projected(nested, copies)
    if not shape.slice_key:
        return child
    # The exact generated binding guarantees two projections of one
    # ordered port list in this very slice. Count fields only when present
    # on every entry in their own projection, never across other snapshots.
    return child | _projected(shape, rows)


def witness(targets, params, data, reply, plan, original, *, matching):
    """Only accept scoped ordinary replies or a caller-verified exact binding."""
    if plan is not None and plan.scope_unverified:
        return None
    exact = plan is not None and holmes_io._same_json(plan.params, params)
    bound = exact and "slice_ports" in plan.summary["edits"]
    if not (matching or bound):
        return None
    expr = original if bound else params["jq_expr"]
    try:
        ready = binding.ready_check(expr, data)
        shape = jq._projection(expr, include_lengths=True)
        rows = jq._slice_rows(shape, data, expr=expr)
        if not bound:
            jq._check(shape, data, "nonempty", expr=expr)
            jq._require(not shape.address_index)
    except ValueError:
        return None
    found = set()
    address = "addresses" in binding.fields(original, data) if bound else reply.get("addresses")
    if address:
        found.add("addresses")
    try:
        found.update(_bound(shape, rows) if bound else _projected(shape, rows))
    except ValueError:
        pass
    fields = [k for k in targets if k in found]
    return (fields, ready, exact) if fields else None
