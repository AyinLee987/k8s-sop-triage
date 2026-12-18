"""A bad field location can be visible before a particular null traversal is attributable."""

from __future__ import annotations

from triage import (
    endpoint_query,
    endpoint_retry,
    endpoint_scope,
    query_arguments,
    tool_coach,
)


def observations(history, *, latest_only):
    # Keep a time marker even for an unverified peer. An older error must
    # never fill in the result of a more recent same-scope attempt.
    prior = []
    for pos, req, reply in tool_coach._arrivals(history, latest_only=latest_only):
        action = endpoint_retry._request(req, pos["issued"], pos["turn"])
        if not action:
            continue
        obs = {"visible_from": pos["visible_from"]}
        if query_arguments._plain(req, reply):
            data = endpoint_retry._observation(action, reply, pos["visible_from"])
            if not data.get("inconsistent"):
                obs = data
        prior.append((action, obs))
    return prior


def _supported(action):
    shape = action.shape
    return bool(
        shape
        and shape.port_access == "required"
        and not shape.address_index
        and shape.slice_access != "required"
        and action.params.get("namespace") == "boutique"
        and not endpoint_scope.pending_issue(action.params, shape, require_known=True)
    )


def _state(obs):
    if obs.get("risk_only") == "port_iteration":
        return "ambiguous"
    if obs.get("issue") == "port_iteration":
        return "located"
    return None


def receipts(prior, turn):
    for action, obs in prior:
        if obs["visible_from"] == turn and (state := _state(obs)) and _supported(action):
            yield {
                "stage": "reply",
                "turn": action.turn,
                "issued": action.call,
                "visible_from": turn,
                "state": state,
                "possible_sources": endpoint_query._possible_iterators(action.shape),
            }


def _barrier_scope(request):
    # The tool can echo an empty selector as null. Use this equivalence
    # only to withhold older evidence, never to promote a new witness.
    namespace, label, field = request.scope
    return namespace, label or None, field or None


def controls(action, decision, prior):
    numbers = decision["controls"]
    if not numbers:
        return []
    sources = [(req, obs) for req, obs in prior if req.call in numbers]
    latest = max(obs["visible_from"] for _, obs in sources)
    for req, obs in prior:
        if obs["visible_from"] < latest or _barrier_scope(req) != _barrier_scope(action):
            continue
        if req.selection is None or (req.selection == action.selection and req.scope != action.scope):
            return []
    return sources


def draft(action, sources):
    if not _supported(action):
        return None
    result = {
        "stage": "draft",
        "turn": action.turn,
        "issued": action.call,
        "iterators": endpoint_query._possible_iterators(action.shape),
    }
    if not sources:
        return result
    states = {_state(obs) if _supported(req) else None for req, obs in sources}
    if len(states) == 1 and None not in states:
        result.update(prior=sorted(req.call for req, _ in sources), prior_state=states.pop())
    return result
