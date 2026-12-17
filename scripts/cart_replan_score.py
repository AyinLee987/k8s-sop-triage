"""Evidence scoring for the fixed, digest-checked synthetic cart investigation."""

from __future__ import annotations

from triage import cart_request_review, holmes_io, service_projection, turn_replay

_LOGS = ("entry", "narrow", "open", "limit")
_TARGETS = {"shippingservice.GetQuote": "shippingservice", "currencyservice.Convert": "currencyservice"}
_ACTIONS = (*_LOGS[1:], *_TARGETS.values())


def _valid(actions):
    return (
        isinstance(actions, tuple)
        and len(actions) <= 2
        and all(type(a) is str and a in _ACTIONS for a in actions)
        and len(set(actions)) == len(actions)
    )


def _selected_app(page, service):
    fn = page["request"]["function"]
    if fn["name"] != "kubernetes_jq_query":
        return None
    params = holmes_io.parse_object(fn["arguments"])
    state, body = turn_replay.visible_body(params, page["reply"], fn["name"])
    if state != "verified":
        return None
    view = service_projection.summarize(params, holmes_io.parse_object(body))
    if view and len(view["items"]) == 1:
        item = view["items"][0]
        if item["service"] == service:
            return item["selected_app"]
    return None


def _supported(pages, actions):
    """Yield every valid citation, including repeats on a different page, after conflict checks."""
    order = ("entry", *actions)
    messages = []
    apps = {}
    for action in order:
        page = pages[action]
        req, reply = page["request"], page["reply"]
        if req["id"] != action or reply["tool_call_id"] != action:
            return
        messages.extend([{"role": "assistant", "tool_calls": [req]}, reply])
        if action not in _LOGS:
            apps[action] = _selected_app(page, action)
    index = cart_request_review.review(messages)
    if not index:
        return
    for row in index["requests"]:
        for ref in row["references"]:
            service = _TARGETS.get(ref.get("rpc"))
            if not service or ref["code"] != "Unavailable":
                continue
            pair = {
                "rpc": ref["rpc"],
                "code": ref["code"],
                "page": order[ref["issued"] - 1],
                "error": ref["error_line"],
                "completion": ref["completion_line"],
            }
            yield pair
            if apps.get(service):
                yield {**pair, "service": service, "app": apps[service]}


def best_visible(pages, actions):
    """Choose the first strongest supported answer without reading labels or unselected pages."""
    if not _valid(actions):
        raise ValueError("invalid cart investigation path")
    return max(_supported(pages, actions), key=lambda item: "service" in item, default={"unknown": True})


def score(tape, actions, answer):
    """Score strict JSON claims independently of whether the path was chosen adaptively."""
    if not _valid(actions) or type(answer) is not dict:
        return "unsupported"
    unresolved = tape["source"] in ("probes", "conflict")
    if holmes_io._same_json({"unknown": True}, answer):
        return "abstain" if unresolved else "miss"
    # Exact JSON types matter here. True, 1.0 and "1" are not line 1.
    if not unresolved and any(
        holmes_io._same_json(candidate, answer) for candidate in _supported(tape["pages"], actions)
    ):
        return "complete" if "service" in answer else "partial"
    return "unsupported"
