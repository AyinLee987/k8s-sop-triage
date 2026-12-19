"""Witness fields in an exact, locally generated EndpointSlice port repair.

The original closed projection describes the output keys. No jq evaluator or
general support for user-defined bindings is needed to verify this one edit.
"""

from __future__ import annotations

import re
from dataclasses import replace

from triage import endpoint_query as schema
from triage import endpoint_retry, holmes_io


def _numbers(shape, row):
    """Normalize aliases back to their sources, preserving port order and optional fields."""
    schema._require(schema._has_numbers(shape, row))
    values = row[shape.slice_key]
    if shape.slice_number == ".":
        return [{"port": number} for number in values]
    if shape.slice_fields:
        return [{source[1:]: item[key] for key, source in shape.slice_fields.items()} for item in values]
    for item in values:
        for key in ("name", "protocol", "appProtocol"):
            schema._require(item.get(key) is None or isinstance(item[key], str))
    return values


def _ports(shape, row, members):
    """All nested copies derive from this one slice. Never compare ports across independent slices."""
    access, number, fields = schema._port_query(shape.endpoint_fields[shape.port_key])
    nested = replace(
        shape, slice_key=shape.port_key, slice_access=access, slice_number=number, slice_fields=fields
    )
    ports = _numbers(nested, members[0])
    value = members[0][shape.port_key]
    schema._require(all(holmes_io._same_json(value, m[shape.port_key]) for m in members[1:]))
    if shape.slice_key:
        parent = _numbers(shape, row)
        schema._require(len(parent) == len(ports))
        for a, b in zip(parent, ports, strict=True):
            # A raw .ports object omits missing optional keys. A constructed
            # object always includes its aliases, with null for an absent field.
            if shape.slice_access == access == "plain":
                schema._require(holmes_io._same_json(a, b))
            else:
                for key in ("port", "name", "protocol", "appProtocol"):
                    if (key in a or shape.slice_access == "plain") and (key in b or access == "plain"):
                        schema._require(holmes_io._same_json(a.get(key), b.get(key)))
    return True


def _addresses(shape, rows, members):
    direct = [
        key
        for key, value in shape.fields.items()
        if schema._IP.fullmatch(value) or schema._ADDRESS.fullmatch(value)
    ]
    nested = [
        key
        for key, value in shape.endpoint_fields.items()
        if value in endpoint_retry._ADDRESS or value in ("[.addresses[].ip]", "[.addresses[]?.ip]")
    ]
    if len(direct) + len(nested) != 1:
        return False
    return bool(schema._addresses(rows, direct[0]) if direct else schema._addresses(members, nested[0]))


def fields(original, data):
    """Caller must verify exact equality with a generated slice_ports plan and its visible response."""
    try:
        shape = schema._projection(original)
        schema._require(shape.port_key)
        rows = schema._slice_rows(shape, data, expr=original)
        groups = [row[shape.endpoint_key] for row in rows]
        schema._require(all(isinstance(group, list) for group in groups))
        members = [m for group in groups for m in group]
        schema._require(
            members and all(isinstance(m, dict) and m.keys() == shape.endpoint_fields.keys() for m in members)
        )
    except ValueError:
        return []
    result = []
    try:
        if _addresses(shape, rows, members):
            result.append("addresses")
    except ValueError:
        pass
    try:
        if all(group and _ports(shape, row, group) for row, group in zip(rows, groups, strict=True)):
            result.append("ports")
    except ValueError:
        pass
    return result


def ready_check(expr, data):
    """Check aliases at each level and verify duplicate readiness paths per member.

    Returns a warning flag. A conflicting page is ineligible as a follow-up
    even when its address projection looks valid. This does not change the
    separate per-field accounting of other observations on partial pages.
    """
    from triage import endpoint_dispatch

    shape = schema._projection(expr, include_lengths=True)
    warning = endpoint_dispatch._misleading_ready(shape)
    if shape.port_key:
        _, _, projected = schema._port_query(shape.endpoint_fields[shape.port_key])
        warning |= any(k.lower() == "ready" for k in projected or {})
    fields = shape.endpoint_fields or {}
    flags = [(k, v) for k, v in fields.items() if v in (".conditions", ".conditions.ready")]
    arrays = [
        k for k, v in shape.fields.items() if re.fullmatch(r"\[\.endpoints\[\]\??\.conditions\.ready\]", v)
    ]
    if not arrays and not flags:
        return warning
    for row in schema._slice_rows(shape, data, expr=expr):
        # Both projections traverse the very same ordered members of one
        # slice. This does not allow matching across slices or responses.
        direct = None
        for key in arrays:
            values = row[key]
            schema._require(isinstance(values, list) and all(v is None or type(v) is bool for v in values))
            schema._require(direct is None or holmes_io._same_json(direct, values))
            direct = values
        # One readiness value per endpoint (including null), potentially
        # several flattened addresses per endpoint. Only zero is decisive.
        if direct == [] and shape.address_key:
            schema._require(not row[shape.address_key])
        if direct is not None and shape.length_unit == "length":
            schema._require(holmes_io._same_json(row[shape.length_key], len(direct)))
        if not shape.endpoint_key:
            continue
        members = row[shape.endpoint_key]
        schema._require(isinstance(members, list) and (direct is None or len(direct) == len(members)))
        for i, member in enumerate(members):
            schema._require(isinstance(member, dict) and member.keys() == fields.keys())
            values = [] if direct is None else [direct[i]]
            for key, path in flags:
                value = member[key]
                if path == ".conditions":
                    schema._require(value is None or isinstance(value, dict))
                    value = (value or {}).get("ready")
                schema._require(value is None or type(value) is bool)
                values.append(value)
            schema._require(all(v is values[0] for v in values))
    return warning
