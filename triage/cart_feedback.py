"""Optional cart hints at the Holmes tool message boundary. No reissue or client edits."""

from __future__ import annotations

import json
from copy import deepcopy

from triage import (
    cart_rpc_review,
    feedback_adapter,
    holmes_io,
    query_review,
    tool_evidence,
    turn_replay,
)

MODE = "cart-rpc-retry-v1"
TOOL = "fetch_pod_logs"
KEY = "cart_rpc_hint"
_CALLERS = {
    "cartservice.GetCart": "cart",
    "shippingservice.GetQuote": "quote",
    "currencyservice.Convert": "convert",
}
_HINTS = {
    "cart": "If the frontend matches v0.10.3, GET /cart saw a GetCart error. Check the target and handler entry before attributing it.",
    "quote": "If the frontend matches v0.10.3, GET /cart saw a GetQuote error. Check the actual target, version and handler entry.",
    "convert": "If the frontend matches v0.10.3, GET /cart saw a Convert error after the quote. Check the shipping currency and RPC target.",
    "unpaired": "GET /cart returned 500. Match the frontend error by request ID before naming a failed call.",
    "ping": (
        "GET /cart returned 500. Excluding ping can hide shipping errors. "
        "If filtering probes, narrow only ping to a whole word in the same window. Pair errors by request ID."
    ),
    "unknown": "The paired GET /cart error does not identify the failed call. Check the frontend version and RPC trace.",
    "mixed": "This page does not establish one failed call for all GET /cart errors. Check each request separately.",
}
CALLERS = frozenset(_CALLERS.values())


def _suggest(params, message, *, retry=False):
    if (
        not isinstance(message, dict)
        or message.get("role") != "tool"
        or message.get("name") != TOOL
        or not isinstance(cid := message.get("tool_call_id"), str)
        or not cid.strip()
        or not tool_evidence.status_ok(message, "success")
        or not isinstance(params, dict)
    ):
        return None
    state, body = turn_replay.visible_body(params, message, TOOL)
    return _choice(params, body, retry=retry) if state == "verified" else None


def _choice(params, body, *, retry):
    if not (page := cart_rpc_review.reply(params, body)):
        return None
    kinds = set()
    for group in page["groups"]:
        if group["state"] == "caller":
            kinds.add(_CALLERS[group["rpc"]])
        else:
            kinds.add("unknown" if group["state"] == "unrecognized" else "unpaired")
    kind = next(iter(kinds)) if len(kinds) == 1 else "mixed"
    if retry is True and kind == "unpaired":
        from triage import cart_exclusion_retry

        plan = cart_exclusion_retry.plan(params, body)
        if plan and plan["action"] == "preview" and plan["reason"] == "word_boundary":
            kind = "ping"
    return kind, _HINTS[kind]


def suggest(params, message, *, retry=False):
    """Compute one fixed string from an issued query and a visible reply alone."""
    try:
        return _suggest(params, message, retry=retry)
    except (TypeError, ValueError, RecursionError):
        return None


def trial(request, call, *, retry=False):
    """Return a checked alternative message for one already completed call, or None.

    No dispatch and no in-place history update. The original client result
    can veto a hint but can never supply a missing error or completion.
    """
    if not isinstance(request, dict) or not isinstance(fn := request.get("function"), dict):
        return None
    if fn.get("name") != TOOL or not (params := query_review._object(fn.get("arguments"))):
        return None
    try:
        client = deepcopy(call.to_client_dict())
        result = client["result"]
        cid = request["id"]
        if (
            client["tool_call_id"] != cid
            or client["tool_name"] != TOOL
            or result.get("status") != "success"
            or result.get("images")
            or "params" not in result
            or not isinstance(result.get("data"), str)
        ):
            return None
        original = deepcopy(call.to_llm_message())
        if (
            original.get("tool_call_id") != cid
            or tool_evidence.result_problem(client, params, message=original)
            or not (choice := suggest(params, original, retry=retry))
        ):
            return None
        issue, body = tool_evidence.unpack(original["content"], params, cid, TOOL, require_echo=True)
        if issue or body != result["data"].replace("\r\n", "\n"):
            return None
        kind, hint = choice
        tagged = deepcopy(call.to_llm_message(extra_metadata={KEY: hint}))
        if (
            not tool_evidence.only_hint(original, tagged, KEY, hint)
            or not holmes_io._same_json(original, call.to_llm_message())
            or not holmes_io._same_json(client, call.to_client_dict())
        ):
            return None
        return kind, tagged
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
        return None


def advice(params, body):
    """Fixed message for the opt-in policy, recomputed from a complete single reply."""
    if isinstance(body, str) and (choice := _choice(params, body, retry=True)):
        return choice[1]
    return None


def adapt(invoke, result_type):
    return feedback_adapter.adapt(
        invoke, result_type, tool=TOOL, key=KEY, advice=advice, marker="_cart_feedback_mode", mode=MODE
    )


def install(dispatcher, result_type):
    feedback_adapter.install(dispatcher, result_type, adapt)


def sample():
    """One synthetic frontend completion and its footer, independent of any stored trace."""
    params = {
        "namespace": "boutique",
        "pod_name": "frontend-synthetic",
        "filter": "request complete|rpc error",
        "exclude_filter": "ping",
        "limit": 3,
        "start_time": "2026-01-02T14:00:00Z",
        "end_time": "2026-01-02T14:02:00Z",
    }
    row = {
        "http.req.id": "synthetic-request",
        "http.req.method": "GET",
        "http.req.path": "/cart",
        "session": "synthetic-session",
        "message": "request complete",
        "http.resp.status": 500,
        "http.resp.took_ms": 12,
        "timestamp": "2026-01-02T14:01:00.042Z",
    }
    return params, "\n".join(
        [
            json.dumps(row),
            "=" * 80,
            "LOG QUERY METADATA",
            "=" * 80,
            "Time Context:",
            "- Query executed at: 2026-01-02T14:03:00Z (UTC)",
            "Query Parameters:",
            "- Pod: frontend-synthetic",
            "- Namespace: boutique",
            "- Log source: Current and previous container logs",
            "- Log time range: 2026-01-02T14:00:00Z (UTC) to 2026-01-02T14:02:00Z (UTC)",
            "Total logs found before filtering: 3",
            "Filtering Applied:",
            "  1. Include filter: 'request complete|rpc error'",
            "     → Matched: 3 logs (100.0% of total)",
            "  2. Exclude filter: 'ping'",
            "     → Excluded: 2 logs",
            "     → Remaining: 1 logs",
            "Display: Showing all 1 filtered logs",
            "=" * 80,
        ]
    )


def check_loaded(result_type, structured_type):
    """Check serializer compatibility before any tool can run."""
    from types import SimpleNamespace

    params, body = sample()
    req = SimpleNamespace(id="local-check", function=SimpleNamespace(name=TOOL, arguments=json.dumps(params)))
    result = structured_type(status="success", params=params, data=body, return_code=0)
    call = result_type(tool_name=TOOL, tool_call_id=req.id, result=result, description="")
    client = deepcopy(call.to_client_dict())
    original = deepcopy(call.to_llm_message())
    tagged = adapt(lambda *_: call, result_type)(None, req, [])
    msg = tagged.to_llm_message()
    if (
        not tool_evidence.only_hint(original, msg, KEY, _HINTS["ping"])
        or tagged.to_llm_message(supports_vision=False) != msg
        or tagged.to_llm_message(extra_metadata={"reserved": True}) != call.to_llm_message({"reserved": True})
        or call.to_llm_message() != original
        or not holmes_io._same_json(client, tagged.to_client_dict())
        or not holmes_io._same_json(client, call.to_client_dict())
    ):
        raise ValueError("unexpected cart feedback serialization")
