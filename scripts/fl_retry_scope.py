"""Recover same-scope opportunities, separately from the two original multi-field requests.

No actions are sent. The public text counts are for manual review, never a classifier of intent.
"""

from scripts import redecision
from scripts.fl_slice_inputs import sources
from triage import endpoint_dispatch, endpoint_retry

JOINT = {("FL07-r3", 24), ("FL10-r3", 38)}


def opportunity(current, prior):
    previous = [
        req
        for req, reply in prior
        if reply.get("issue") == "address_index"
        and reply["visible_from"] <= current.turn
    ]
    if not previous:
        return "no_prior_error"
    scope = [req for req in previous if req.scope == current.scope]
    if not scope:
        return "different_scope"
    if current.shape is None or current.selection is None:
        return "unparsed"
    if not any(req.selection == current.selection for req in scope):
        return "different_filter"
    if endpoint_retry._address_mode(current.shape) == "not_read":
        return "no_address"
    return "eligible"


def public_counts(messages, cid):
    at = next(
        i
        for i, m in enumerate(messages)
        if m["role"] == "tool" and m["tool_call_id"] == cid
    )
    following = next(
        i
        for i, m in enumerate(messages)
        if i > at and m["role"] == "assistant" and m.get("tool_calls")
    )

    def count(items):
        return sum(
            bool((m.get("content") or "").strip())
            for m in items
            if m["role"] == "assistant"
        )

    return count(messages[:at]), count(messages[at + 1 : following + 1])


def records():
    material = {
        (case, issued): (turn, visible)
        for case, issued, _, turn, visible, _ in sources()
    }
    checked = {}
    for case, messages, _ in redecision.histories():
        actions = [r for m in messages for r in m.get("tool_calls") or []]
        ids = {r["id"]: i for i, r in enumerate(actions, 1)}
        # Existing dispatch code truncates at each batch, before the reply.
        _, choices, proposals = endpoint_dispatch.freeze(messages, ids)
        trace = endpoint_retry.scan(messages, ids)
        observations = {r["call"]: r for r in trace["observations"]}
        previous = []
        for step in choices:
            j = step["call"]
            turn, visible = material[case, j]
            req = actions[j - 1]
            current = endpoint_retry._request(req, j, turn)
            if step["turn"] != turn or observations[j]["visible_from"] != visible:
                raise ValueError("wrong clock")
            status = opportunity(current, previous)
            risk = bool(current.shape and current.shape.address_index)
            observed = observations[j].get("issue") == "address_index"
            if observed and not risk:
                raise ValueError("unmatched observation")
            if j in proposals:
                revised = proposals[j]
                original = current.params["jq_expr"]
                if (
                    status != "eligible"
                    or original.count(".ip") != 1
                    or revised
                    != {**current.params, "jq_expr": original.replace(".ip", "")}
                ):
                    raise ValueError("unexpected repair")
            checked[case, j] = {
                "opportunity": status,
                "at_risk": risk if current.shape else None,
                "confirmed": observed,
                "preview": step["status"],
                "turn": turn,
                "visible": visible,
                "public_counts": public_counts(messages, req["id"])
                if (case, j) in JOINT
                else None,
            }
            previous.append((current, observations[j]))
    if (
        checked.keys() != material.keys()
        or len(checked) != 31
        or sum(r["confirmed"] for r in checked.values()) != 7
    ):
        raise ValueError("archive changed")
    return checked


if __name__ == "__main__":
    from collections import Counter

    rows = records()
    print(Counter(item["opportunity"] for item in rows.values()))
    for key, item in rows.items():
        if item["opportunity"] != "no_prior_error" or key in JOINT:
            print(key, item)
