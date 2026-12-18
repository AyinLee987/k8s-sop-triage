"""Count visible EndpointSlice facts without joining independent arrays or inferring service health.

The caller must link the reply to its request. No raw field, target or value
is included in the returned counts. Zeros count witnesses, never absences.
"""

from __future__ import annotations

from triage import cart_slice_fields, endpoint_retry, query_review
from triage import endpoint_query as schema


def _ready(fields, member):
    """A single explicit boolean, possibly projected multiple times."""
    flags = []
    for key, projection in fields.items():
        if projection == ".conditions":
            conditions = member[key]
            flags.append(conditions.get("ready") if isinstance(conditions, dict) else None)
        elif projection == ".conditions.ready":
            flags.append(member[key])
    if flags and type(flags[0]) is bool and all(v is flags[0] for v in flags):
        return flags[0]
    return None


def _entries(values, *, strict=False):
    if not isinstance(values, list) or not all(isinstance(v, str) and v.strip() for v in values):
        schema._require(not strict)
        return 0
    return len(values)


def _port_tuple(shape, port):
    """Port aliases are read by source expression. A number alone is insufficient."""
    if not isinstance(port, dict):
        return None
    if shape.slice_fields:
        # _has_numbers already checked projected keys and duplicate aliases.
        port = {v[1:]: port[k] for k, v in shape.slice_fields.items()}
    name, protocol = port.get("name"), port.get("protocol")
    if not all(isinstance(value, str) and value.strip() for value in (name, protocol)):
        return None
    return name, protocol, port["port"]


def _match(shape, row, target):
    tuples = [_port_tuple(shape, port) for port in row[shape.slice_key]]
    if target in tuples:
        return "target_ready"
    return "target_unresolved" if None in tuples else "target_other"


def _target_valid(target):
    return (
        isinstance(target, tuple)
        and len(target) == 3
        and all(isinstance(v, str) and v.strip() for v in target[:2])
        and type(target[2]) is int
        and 1 <= target[2] <= 65535
    )


def _count(shape, rows, target, *, address_states=False):
    result = {
        "slice_rows": len(rows),
        "slices_with_ports": 0,
        "member_rows": 0,
        "addressed_members": 0,
        "address_entries": 0,
        "ready_true": 0,
        "ready_false": 0,
        "ready_addressed": 0,
        "joint_rows": 0,
        "joint_ready": 0,
    }
    if address_states:
        result.update(
            addresses_ready=0, addresses_not_ready=0, addresses_unknown=0, addresses_unlinked=0
        )
    if target is not None:
        result.update(target_ready=0, target_other=0, target_unresolved=0)
    fields = shape.endpoint_fields or {}
    address_keys = [k for k, v in fields.items() if v in endpoint_retry._ADDRESS]
    schema._require(not (shape.endpoint_key and shape.address_key) and len(address_keys) <= 1)
    for row in rows:
        numbers = bool(shape.slice_key and schema._has_numbers(shape, row))
        result["slices_with_ports"] += int(numbers)
        if shape.address_key:
            # No positional join to another list, even if lengths agree.
            entries = _entries(row[shape.address_key], strict=address_states)
            result["address_entries"] += entries
            if address_states:
                result["addresses_unlinked"] += entries
        if not shape.endpoint_key:
            continue
        members = row[shape.endpoint_key]
        schema._require(isinstance(members, list))
        result["member_rows"] += len(members)
        match = _match(shape, row, target) if numbers and target is not None else "target_unresolved"
        for member in members:
            schema._require(isinstance(member, dict) and member.keys() == fields.keys())
            addresses = _entries(member[address_keys[0]], strict=address_states) if address_keys else 0
            flag = _ready(fields, member)
            result["address_entries"] += addresses
            if address_states:
                key = "addresses_unknown"
                if flag is not None:
                    key = "addresses_ready" if flag else "addresses_not_ready"
                result[key] += addresses
            result["addressed_members"] += int(bool(addresses))
            result["ready_true"] += int(flag is True)
            result["ready_false"] += int(flag is False)
            if not addresses or flag is None:
                continue
            result["joint_rows"] += int(numbers)
            if flag:
                result["ready_addressed"] += 1
                result["joint_ready"] += int(numbers)
                if target is not None:
                    result[match] += 1
    return result


def summarize(params, data, *, target=None, address_states=False):
    """Summarize rows returned by a linked reply. Unknown or invalid shapes yield None.

    Optional target is an explicit (name, protocol, number) tuple for a slice
    port, not a Service port mapping. Its three counts partition only members
    with a projected address and an explicit true readiness flag.

    address_states partitions address occurrences by the explicit flag on the
    same member. Flat arrays are unlinked even if another list contains flags.
    """
    if type(address_states) is not bool:
        raise ValueError("expected a boolean address count option")
    if target is not None and not _target_valid(target):
        raise ValueError("expected a named port, protocol and number")
    params, data = query_review._object(params), query_review._object(data)
    params = query_review.service_scope_params(params, data)
    if (
        not query_review._valid_query("jq", params)
        or params["kind"].lower() != endpoint_retry._RESOURCE
        or query_review._classify("jq", params, data) not in ("nonempty", "empty")
        or data["scope"]["api_version"] != endpoint_retry._VERSION
    ):
        return None
    try:
        if cart_slice_fields.split(params["jq_expr"])[1] is not None:
            from triage import endpoint_overlap, service_targets

            # Only the verified service label controls which rows can carry
            # ports. A numeric match on a different service cannot fill them.
            shape, filtered, service, address, _ = endpoint_overlap._member_plan(params["jq_expr"])
            schema._require(params["namespace"] == "boutique")
            rows = endpoint_overlap._member_rows(params, data, shape, filtered, service)
            service_targets._group(shape, rows, service, address)
            return _count(shape, rows, target, address_states=address_states)
        shape = schema._projection(params["jq_expr"], include_lengths=True)
        schema._require(not shape.address_index)
        if (shape.wrapped and data["results"] == [[]]) or (not shape.wrapped and data["results"] == []):
            rows = []
        else:
            rows = schema._slice_rows(shape, data, expr=params["jq_expr"], allow_empty=True)
        schema._require(endpoint_retry._consistent_counts(shape, rows))
        if address_states and rows:
            from triage import endpoint_binding

            # Only use separate arrays to veto contradictory flags. They
            # can never establish which addresses belong to which member.
            endpoint_binding.ready_check(params["jq_expr"], data)
        return _count(shape, rows, target, address_states=address_states)
    except (ValueError, RecursionError):
        return None


def _reply_fields(request, reply, visible, mode):
    note = endpoint_retry._observation(request, reply, visible, replay_mode=mode)
    result = {}
    if note.get("risk_only") == "port_iteration":
        result["issue"] = "ambiguous_iteration"
    elif note.get("issue"):
        result["issue"] = note["issue"]
    if note["category"] == "nonempty" and not note.get("inconsistent"):
        data, _ = endpoint_retry._reply(request, reply, replay_mode=mode)
        counts = summarize(request.params, data)
        if counts is not None:
            result["counts"] = counts
    return result


def annotate(messages, indices, events, *, replay_mode=None):
    """Attach suggestions at issue time and facts at return time separately.

    Called after validating the coordinate mapping. The only archive input is
    the numeric index. Never serialize the private expression or parameter map.
    """
    from triage import endpoint_dispatch

    issued, pending = {}, {}
    turn = 0
    for pos, msg in enumerate(messages):
        if msg["role"] == "assistant":
            turn += 1
            relevant = False
            for req in msg.get("tool_calls") or ():
                cid = req["id"]
                issued[cid] = index = indices[cid]
                request = endpoint_retry._request(req, index, turn)
                if request:
                    pending[cid] = request
                    relevant = True
            if not relevant:
                continue
            for choice in endpoint_dispatch.plan(messages[: pos + 1], issued, replay_mode=replay_mode):
                if choice.status in ("offer", "review"):
                    events[choice.call - 1]["endpoint_plan"] = {
                        "action": choice.status,
                        "reason": choice.reason,
                        "controls": list(choice.controls),
                    }
        elif msg["role"] == "tool":
            cid = msg["tool_call_id"]
            request = pending.pop(cid, None)
            if request and (facts := _reply_fields(request, msg, turn + 1, replay_mode)):
                events[request.call - 1]["endpoint_reply"] = facts
