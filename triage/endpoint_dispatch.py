"""Offer one local edit before recording a batch. No tool access or in-place changes.

The proposal contains a private, unexecuted expression. Only summary() is for
export. Same filter does not guarantee stable data, API resolution or recovery.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass, field

from triage import endpoint_query as schema
from triage import endpoint_repair, endpoint_retry, endpoint_scope, query_review

_ADDRESS_KEYS = {"ips", "addrs", "ip", "addresses", "address", "hosts", "peers", "a", "addr"}
_MEMBER_KEYS = {"e", "eps", "ep", "endpoints", "members", "entries", "items", "backends", "targets"}


@dataclass(frozen=True)
class Proposal:
    call: int
    turn: int
    status: str
    reason: str
    controls: tuple[int, ...] = ()
    expression: str | None = field(default=None, repr=False)

    def summary(self):
        return {
            "call": self.call,
            "turn": self.turn,
            "status": self.status,
            "reason": self.reason,
            "controls": list(self.controls),
        }


def _key(params):
    """A conservative collision check, deliberately stricter than a raw dict comparison.

    Treat missing nullable selectors like null. Ignore formatting outside literal
    strings in supported projections. Do not generalize to jq equivalence.
    """
    expr = params["jq_expr"]
    try:
        shape = schema._compact(expr)
        literals = tuple(
            "~" if m[0] == r'"\(.port)"' else json.loads(m[0]) for m in schema._LITERAL.finditer(expr)
        )
        text = (shape, literals)
    except (ValueError, RecursionError):
        text = (expr,)
    return (
        params.get("namespace"),
        params.get("label_selector") or None,
        params.get("field_selector") or None,
        text,
    )


def _inventory(messages, issued):
    requests, replies, keys = {}, set(), Counter()
    pending = set()
    uncertain = False
    for msg in messages:
        if msg["role"] == "tool":
            cid = msg["tool_call_id"]
            pending.remove(cid)
            replies.add(issued[cid])
            continue
        if pending:
            uncertain = True  # A new message interrupted the response batch.
        if msg["role"] != "assistant":
            continue
        for req in msg.get("tool_calls") or ():
            pending.add(req["id"])
            fn = req.get("function")
            if not isinstance(fn, dict) or not isinstance(fn.get("name"), str):
                uncertain = True
                continue
            if fn["name"] != endpoint_retry._TOOL:
                continue
            params = query_review._object(fn.get("arguments"))
            if not params or not isinstance(params.get("kind"), str):
                uncertain = True
                continue
            if params["kind"].lower() != endpoint_retry._RESOURCE:
                continue
            # Include omitted nulls when guarding against prior or parallel
            # duplicates. Never promote an incomplete request into evidence.
            complete = dict.fromkeys(("namespace", "label_selector", "field_selector")) | params
            if req.get("type", "function") != "function" or not query_review._valid_query("jq", complete):
                uncertain = True
                continue
            keys[_key(params)] += 1
            call = issued[req["id"]]
            requests[call] = endpoint_retry._request(req, call, 0)
    return requests, replies, keys, uncertain


def _misleading_ready(shape):
    for key, value in shape.fields.items():
        if key.lower() == "ready" and not re.fullmatch(r"\[\.endpoints\[\]\??\.conditions\.ready\]", value):
            return True
    return any(
        key.lower() == "ready" and value != ".conditions.ready"
        for key, value in (shape.endpoint_fields or {}).items()
    ) or any(key.lower() == "ready" for key in (shape.slice_fields or {}))


def _address_edit(request):
    """Only delete an access suffix. Reparse the proposed projection before offering it."""
    shape = request.shape
    if (
        _misleading_ready(shape)
        or shape.port_key
        or shape.address_key
        or shape.length_key
        or shape.slice_access == "required"
        or endpoint_retry._ADDRESS.intersection((shape.endpoint_fields or {}).values())
        or (shape.address_index == "direct" and shape.endpoint_key)
        or (shape.endpoint_key and shape.endpoint_key.lower() not in _MEMBER_KEYS)
    ):
        return None
    fields = shape.fields if shape.address_index == "direct" else shape.endpoint_fields
    keys = [key for key, value in fields.items() if value.endswith(".ip]")]
    if len(keys) != 1 or keys[0].lower() not in _ADDRESS_KEYS:
        return None
    expr = request.params["jq_expr"]
    revised = endpoint_repair._rewrite(expr)
    if not revised or len(expr) - len(revised) != 3:
        return None
    try:
        after = schema._projection(revised)
        if (
            after.address_index
            or after.wrapped != shape.wrapped
            or endpoint_retry._selection(revised) != request.selection
        ):
            return None
        expected = {k: v.replace(".ip]", "]") for k, v in shape.fields.items()}
        if after.fields != expected:
            return None
        return revised
    except (ValueError, RecursionError):
        return None


def _unverified(request, old, observation, latest):
    if observation["visible_from"] >= latest and endpoint_retry._shadows(request, old):
        return True
    return (
        old.scope == request.scope
        and old.selection in (None, request.selection)
        and (
            old.shape is None
            or observation["category"] == "unverified"
            or observation.get("inconsistent", False)
        )
    )


def _assess(step, requests, replies, keys, uncertain, observations):
    call = step["call"]
    request = requests.get(call)

    def decision(status, reason, expr=None):
        return Proposal(call, step["turn"], status, reason, tuple(step["controls"]), expr)

    if not request:
        return decision("hold", "incomplete_batch")
    if step["relation"] != "same_filter":
        return decision("hold", step["relation"])
    if keys[_key(request.params)] != 1:
        return decision("hold", "original_collision")
    if step["length_unit"] == "characters":
        return decision("review", "character_length")
    if step["ready_label"]:
        return decision("review", "readiness_not_filtered")
    latest = max(observations[n]["visible_from"] for n in step["controls"])
    if step["dropped"]:
        # scan() excludes unverifiable replies from its positive controls.
        # A tied or newer one can still invalidate a comparison with an older
        # projection. A later verified control supersedes this veto.
        for n, observation in observations.items():
            if observation["visible_from"] < latest:
                continue
            peer = requests.get(n)
            if peer is None or _unverified(request, peer, observation, latest):
                return decision("hold", "unverified_history")
        return decision("review", "field_omitted")
    if not step["risks"]:
        return decision("hold", "no_access_risk")
    if step["risks"] != ["address_index"] or step["repeated"] != ["address_index"]:
        return decision("review", "unconfirmed_or_multiple")
    if uncertain:
        return decision("hold", "incomplete_batch")
    revised = _address_edit(request)
    if not revised:
        return decision("review", "projection_needs_review")
    if keys[_key({**request.params, "jq_expr": revised})]:
        return decision("hold", "candidate_collision")
    # A mixed parallel batch, a newer nonconfirming result or an unverified
    # reply for the same scope disqualifies an automatic experiment.
    # Call numbers can be issued positions or archive slots. Check the
    # whole batch before using any one member to suggest a missing field.
    prior = replies.intersection(requests)
    if any(requests[n] is None for n in prior):
        return decision("hold", "incomplete_history")
    for index in prior:
        if _unverified(request, requests[index], observations[index], latest):
            return decision("hold", "unverified_history")
    controls = set(step["controls"])
    if not controls <= prior:
        return decision("hold", "incomplete_history")
    if not controls.issubset(step["previous_errors"]):
        return decision("hold", "conflicting_controls")
    if step["ports"] == "not_read" and any(
        endpoint_retry._port_mode(requests[n].shape) != "not_read" for n in controls
    ):
        return decision("review", "field_omitted")
    if request.params.get("namespace") == "boutique" and (
        issue := endpoint_scope.pending_issue(request.params, request.shape, require_known=True)
    ):
        return decision("review", issue)
    return decision("offer", "drop_ip", revised)


def plan(messages, issued, *, replay_mode=None) -> tuple[Proposal, ...]:
    """Inspect only the last assistant batch in a prefix ending immediately before dispatch.

    Pass call numbers, not outcomes. Inspect all simultaneous proposals before
    adopting any. No later response or original tool archive is an input.
    """
    schema._require(isinstance(messages, (tuple, list)) and messages and isinstance(issued, dict))
    last = messages[-1]
    schema._require(isinstance(last, dict) and last.get("role") == "assistant")
    replay = endpoint_retry.scan(messages, issued, replay_mode=replay_mode)
    current = {issued[req["id"]] for req in last.get("tool_calls") or ()}
    batch = [step for step in replay["decisions"] if step["call"] in current]
    if not batch:
        return ()
    requests, replies, keys, uncertain = _inventory(messages, issued)
    observations = {item["call"]: item for item in replay["observations"]}
    choices = [_assess(step, requests, replies, keys, uncertain, observations) for step in batch]
    # Reject both sides of a collision. Never privilege order or completion speed.
    candidates = {
        p.call: _key({**requests[p.call].params, "jq_expr": p.expression})
        for p in choices
        if p.expression is not None
    }
    counts = Counter(candidates.values())
    return tuple(
        Proposal(p.call, p.turn, "hold", "candidate_collision", p.controls)
        if p.call in candidates and counts[candidates[p.call]] > 1
        else p
        for p in choices
    )


def freeze(messages, indices, *, replay_mode=None):
    """Freeze each issue-time choice. The third return value is private and never for export."""
    issued, choices, proposed = {}, [], {}
    jq = 0
    for pos, message in enumerate(messages):
        if message["role"] != "assistant":
            continue
        batch = message.get("tool_calls") or []
        for req in batch:
            cid = req["id"]
            schema._require(cid not in issued)
            issued[cid] = indices[cid]
        n = sum(r["function"]["name"] == endpoint_retry._TOOL for r in batch)
        if not n:
            continue
        jq += n
        current = {issued[req["id"]]: req for req in batch}
        for proposal in plan(messages[: pos + 1], issued, replay_mode=replay_mode):
            choices.append(proposal.summary())
            schema._require((proposal.status == "offer") == (proposal.expression is not None))
            if proposal.expression is None:
                continue
            req = endpoint_retry._request(current[proposal.call], proposal.call, proposal.turn)
            schema._require(req and proposal.expression != req.params["jq_expr"])
            proposed[proposal.call] = dict(req.params, jq_expr=proposal.expression)
    schema._require(issued == indices)
    return jq, choices, proposed
