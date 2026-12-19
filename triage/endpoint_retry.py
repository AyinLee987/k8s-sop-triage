"""Make a projection check *at issue time*, then independently observe the visible reply.

No query execution or comparison of a tool request with a future result. Only
the two public lists leave scan(). A repeated operation is not a repeated error
until its own response is independently verified.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from triage import endpoint_query as eq
from triage import query_review, tool_evidence, turn_replay

_TOOL = "kubernetes_jq_query"
_RESOURCE = "endpointslices"
_VERSION = "discovery.k8s.io/v1"
_ADDRESS = {".addresses", "[.addresses[]]", "[.addresses[]?]"}


@dataclass(frozen=True)
class _Request:
    call: int
    turn: int
    params: dict = field(repr=False)
    shape: eq._Shape | None = field(repr=False)
    selection: tuple | None = field(repr=False)
    compact_request: dict | None = field(default=None, repr=False)

    @property
    def scope(self):
        return tuple(self.params.get(k) for k in ("namespace", "label_selector", "field_selector"))


def _barrier_scope(request):
    # The tool can echo an empty selector as null. Use this equivalence
    # only to withhold older evidence, never to promote a new witness.
    namespace, label, field = request.scope
    return namespace, label or None, field or None


def _shadows(action, peer):
    """An unrecognized projection or an equivalent empty scope cannot be skipped."""
    return _barrier_scope(action) == _barrier_scope(peer) and (
        peer.selection is None or (peer.selection == action.selection and peer.scope != action.scope)
    )


def _selection(expr):
    """Compare in-expression filters without erasing their actual literals."""
    compact = eq._compact(expr)
    before = compact.partition("{")[0]
    if "select(" not in before:
        return ()
    # _projection checked the prefix. Every literal in an accepted predicate
    # is a JSON string. Ignore formatting outside the literal only.
    literals = [m[0] for m in eq._LITERAL.finditer(expr)]
    count = before.count("@")
    eq._require(count and len(literals) >= count and "~" not in before)
    return before[before.index("select(") :], tuple(json.loads(s) for s in literals[:count])


def _issue_params(params, *, observe=False):
    """Validate optional selectors for a pending request. Never send this copy."""
    if (
        not isinstance(params, dict)
        or (not observe and params.get("namespace") != "boutique")
        or not isinstance(params.get("kind"), str)
        or params["kind"].lower() != _RESOURCE
        or {"label_selector", "field_selector"} <= params.keys()
    ):
        return params
    return {"label_selector": None, "field_selector": None, **params}


def _request(req, call, turn, *, observe=False):
    fn = req.get("function")
    if not isinstance(fn, dict) or fn.get("name") != _TOOL:
        return None
    params = query_review._object(fn.get("arguments"))
    checked = _issue_params(params, observe=observe)
    if not query_review._valid_query("jq", checked) or checked["kind"].lower() != _RESOURCE:
        return None
    expr = params["jq_expr"]
    try:
        shape = eq._projection(expr, include_lengths=True)
        selection = _selection(expr)
    except (ValueError, RecursionError):
        shape = selection = None
    return _Request(call, turn, params, shape, selection, req if checked is not params else None)


def _address_mode(shape):
    if shape.address_index:
        return "string_index"
    if shape.address_key or _ADDRESS.intersection((shape.endpoint_fields or {}).values()):
        return "strings"
    return "not_read"


def _port_mode(shape):
    if shape.port_access:
        return "nested_" + shape.port_access
    if shape.slice_key:
        return "slice"
    return "not_read"


def _decision(request, prior):
    """The caller has not supplied the current response, its status or the final answer."""
    shape = request.shape
    same_api = [(r, obs) for r, obs in prior if r.scope == request.scope]
    same = [(r, obs) for r, obs in same_api if shape and request.selection == r.selection]
    if not prior:
        relation = "first"
    elif not same_api:
        relation = "different_scope"
    elif same:
        relation = "same_filter"
    elif not shape or any(r.shape is None for r, _ in same_api):
        relation = "unknown_filter"
    else:
        relation = "different_filter"
    latest = max((obs["visible_from"] for _, obs in same), default=None)
    controls = [r for r, obs in same if obs["visible_from"] == latest]
    result = {
        "call": request.call,
        "turn": request.turn,
        "relation": relation,
        "address": _address_mode(shape) if shape else "unknown",
        "ports": _port_mode(shape) if shape else "unknown",
        "slice_ports": bool(shape and shape.slice_key),
        "ready_label": bool(shape and shape.ready_addresses),
        "length_unit": shape.length_unit if shape else None,
        "prior": sorted(r.call for r, _ in same),
        "controls": sorted(r.call for r in controls),
        "risks": [],
        "repeated": [],
        "previous_errors": [],
        "ambiguous_prior": [],
        "dropped": [],
        "changed": [],
    }
    if not shape:
        return result
    if shape.address_index:
        result["risks"].append("address_index")
    if shape.port_access:
        result["risks"].append("port_iteration" if shape.port_access == "required" else "port_missing")
    if not same:
        return result
    # Keep ties. A prior address error does not demonstrate that jq reached
    # the nested port iteration in that expression.
    for r, obs in same:
        if obs.get("risk_only") in result["risks"]:
            result["ambiguous_prior"].append(r.call)
        if obs.get("issue") in result["risks"]:
            result["previous_errors"].append(r.call)
            if obs["issue"] not in result["repeated"]:
                result["repeated"].append(obs["issue"])
    for attr, mode in (("address", _address_mode), ("ports", _port_mode)):
        # Compare adjacent visible batches. If simultaneous controls
        # disagree on the operation, do not pick one arbitrarily.
        previous = {mode(r.shape) for r in controls}
        if len(previous) == 1 and "not_read" not in previous:
            if result[attr] == "not_read":
                result["dropped"].append(attr)
            elif result[attr] not in previous:
                result["changed"].append(attr)
    result["ambiguous_prior"].sort()
    result["previous_errors"].sort()
    result["repeated"].sort()
    return result


def _reply(request, message, *, replay_mode=None):
    params = request.params
    if request.compact_request is not None:
        from triage import service_projection

        # Bind the raw arguments first. A compact request is not evidence
        # until the actual receipt confirms every absent selector as null.
        pair = service_projection.visible_jq(request.compact_request, message, replay_mode=replay_mode)
        if not pair:
            return None
        expected = _issue_params(params, observe=True)
        if params.get("namespace") == "boutique":
            if pair[0] != expected:
                return None
        else:
            # Observation only. visible_jq binds the header to the original
            # request without restoring selectors for other namespaces.
            # No bare legacy body can supply missing arguments. _matches_scope
            # below requires explicit nulls for every omitted selector.
            if pair[0] != params or not message["content"].startswith(tool_evidence._ECHO):
                return None
        params, data = expected, pair[1]
    else:
        _, text = turn_replay.visible_body(params, message, _TOOL, replay_mode=replay_mode)
        if text is None:
            return None
        data = query_review._object(text)
    category = query_review._classify("jq", params, data)
    if category in ("unknown", "kind", "other_stderr") or not query_review._matches_scope(
        "jq", params, data["scope"]
    ):
        return None
    if data["scope"]["api_version"] != _VERSION:
        return None
    return data, category


def _address_count(shape, rows):
    if shape.address_key and not shape.endpoint_key:
        return eq._addresses(rows, shape.address_key)
    if not shape.endpoint_key or shape.address_key:
        return None
    keys = [k for k, v in shape.endpoint_fields.items() if v in _ADDRESS]
    if len(keys) != 1:
        return None
    objects = []
    for row in rows:
        endpoints = row[shape.endpoint_key]
        eq._require(isinstance(endpoints, list))
        for endpoint in endpoints:
            eq._require(isinstance(endpoint, dict) and endpoint.keys() == shape.endpoint_fields.keys())
            objects.append(endpoint)
    return eq._addresses(objects, keys[0])


def _consistent_counts(shape, rows):
    # An array count can be compared with its own mapped endpoints only.
    # Flattened addresses may be many-to-one. Serialization length is a
    # different quantity and cannot establish any of these constraints.
    if shape.length_unit != "length":
        return True
    for row in rows:
        n = row[shape.length_key]
        if type(n) is not int or n < 0:
            return False
        if shape.endpoint_key:
            members = row[shape.endpoint_key]
            if not isinstance(members, list) or len(members) != n:
                return False
        if shape.address_key and n == 0 and row[shape.address_key]:
            return False
    return True


def _observation(request, message, visible, *, replay_mode=None):
    note = {"call": request.call, "visible_from": visible, "category": "unverified"}
    pair = _reply(request, message, replay_mode=replay_mode)
    if not pair:
        return note
    data, category = pair
    note["category"] = category
    shape = request.shape
    if not shape:
        return note
    try:
        finding = eq._check(
            shape, data, category, expr=request.params["jq_expr"] if shape.address_index else None
        )
        if category == "nonempty":
            try:
                rows = eq._slice_rows(shape, data, expr=request.params["jq_expr"])
            except ValueError:
                return {**note, "inconsistent": True}
            if not _consistent_counts(shape, rows):
                return {**note, "inconsistent": True}
        if finding:
            if finding["issue"] == "port_iteration":
                sources = finding["possible_sources"]
                if len(sources) > 1:
                    return {**note, "risk_only": "port_iteration", "possible_sources": sources}
            note["issue"] = finding["issue"]
        if category != "nonempty":
            return note
    except ValueError:
        return note
    if shape.slice_key and all(eq._has_numbers(shape, row) for row in rows):
        note["slices_with_ports"] = len(rows)
    if shape.length_unit == "characters" and all(
        type(row[shape.length_key]) is int and row[shape.length_key] >= 0 for row in rows
    ):
        note["serialized_lengths"] = len(rows)
    try:
        if n := _address_count(shape, rows):
            note["addresses"] = n
    except ValueError:
        pass
    return note


def scan(messages, indices, *, replay_mode=None):
    """Read a conversation or any complete message prefix. Do not require a final answer.

    indices carries only the original numbering. Each observation enters prior
    evidence after the tool message arrives. All requests in one assistant
    message therefore see exactly the same evidence.
    """
    turn = 0
    pending, seen, prior = {}, set(), []
    decisions, observations = [], []
    for message in messages:
        eq._require(isinstance(message, dict))
        role = message.get("role")
        if role == "assistant":
            turn += 1
            batch = message.get("tool_calls")
            if batch is None:
                continue
            eq._require(isinstance(batch, list))
            for req in batch:
                eq._require(isinstance(req, dict))
                cid = req.get("id")
                eq._require(isinstance(cid, str) and cid.strip() and cid not in pending)
                call = indices.get(cid)
                eq._require(type(call) is int and call >= 1 and call not in seen)
                seen.add(call)
                pending[cid] = action = _request(req, call, turn)
                if action:
                    decisions.append(_decision(action, prior))
        elif role == "tool":
            cid = message.get("tool_call_id")
            eq._require(isinstance(cid, str) and cid in pending)
            if action := pending.pop(cid):
                observation = _observation(action, message, turn + 1, replay_mode=replay_mode)
                observations.append(observation)
                if observation["category"] != "unverified" and not observation.get("inconsistent"):
                    prior.append((action, observation))
        else:
            eq._require(role in ("user", "system", "developer") and not message.get("tool_calls"))
    return {"decisions": decisions, "observations": observations}
