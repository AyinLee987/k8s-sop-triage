"""Review an exact Pod name in earlier Event results without assuming its current identity."""

from __future__ import annotations

import re

from triage import holmes_io, log_time, query_arguments, query_review, tool_evidence

_LOG = "fetch_pod_logs"
_JQ = "kubernetes_jq_query"
_NS = "boutique"
_POD = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_SORT = ".items | sort_by(.lastTimestamp) | .[] | "
_OBJECT = _SORT + (
    '{t: .lastTimestamp, type: .type, reason: .reason, obj: (.involvedObject.kind + "/" + .involvedObject.name), '
    "msg: (.message | .[0:200])}"
)
_TEXT = _SORT + (
    r'"\(.lastTimestamp) \(.type) \(.reason) \(.involvedObject.kind)/\(.involvedObject.name) '
    r'x\(.count): \(.message)"'
)
_FILTER = re.compile(
    r'\.items\[\] \| select\(\.lastTimestamp > "([0-9T:Z-]{20})" or \.eventTime > "\1"\) \| '
    + re.escape(
        "{t: (.lastTimestamp // .eventTime), type: .type, reason: .reason, "
        "obj: .involvedObject.name, msg: .message, count: .count}"
    )
)
_LINE = re.compile(
    r"(\S+) Normal SuccessfulDelete ReplicaSet/([a-z0-9-]+) x[1-9][0-9]*: Deleted pod: ([a-z0-9-]+)"
)
_INVALID = (
    ValueError,
    KeyError,
    TypeError,
    AttributeError,
    RecursionError,
    OverflowError,
)
ADVICE = (
    "先前事件中有同名 Pod 的删除记录。先核对当前命名空间内的 Pod 名称和 UID。"
    "如需原实例的日志，核实原时段的留存记录。不能凭删除事件断定当前实例不存在，也不要自动改查新副本。"
)


def target(params):
    if params and params.get("namespace") == _NS:
        pod = params.get("pod_name")
        if isinstance(pod, str) and _POD.fullmatch(pod):
            return pod
    return None


def _deleted(row, shape):
    if shape == "text":
        if not isinstance(row, str) or not (match := _LINE.fullmatch(row)):
            return None
        stamp, owner, pod = match.groups()
    elif isinstance(row, dict):
        fields = {"t", "type", "reason", "obj", "msg"}
        if shape == "filtered":
            fields.add("count")
            if type(row.get("count")) is not int or row["count"] <= 0:
                return None
        if (
            row.keys() != fields
            or row["reason"] != "SuccessfulDelete"
            or row["type"] != "Normal"
        ):
            return None
        stamp, owner, msg = row["t"], row["obj"], row["msg"]
        if not isinstance(msg, str) or not msg.startswith("Deleted pod: "):
            return None
        pod = msg[len("Deleted pod: ") :]
        if shape == "object":
            if (
                not isinstance(owner, str)
                or not owner.startswith("ReplicaSet/")
                or len(msg) >= 200
            ):
                return None
            owner = owner.removeprefix("ReplicaSet/")
    else:
        return None
    if log_time.timestamp_ns(stamp) is None or not _POD.fullmatch(pod):
        return None
    parent, _, suffix = pod.rpartition("-")
    if parent and parent == owner and len(suffix) == 5:
        return pod
    return None


def _events(req, reply):
    # Match only projections that preserve reason, object and message. Never execute jq.
    fn = req["function"]
    params = query_review._object(fn["arguments"])
    if not params or params.get("kind") != "events" or params.get("namespace") != _NS:
        return ()
    expr = params.get("jq_expr")
    if expr == _OBJECT:
        shape = "object"
    elif expr == _TEXT:
        shape = "text"
    elif (
        isinstance(expr, str)
        and (match := _FILTER.fullmatch(expr))
        and log_time.timestamp_ns(match[1])
    ):
        shape = "filtered"
    else:
        return ()
    if (
        params.get("field_selector") is not None
        or params.get("label_selector") is not None
        or not tool_evidence.status_ok(reply, "success")
    ):
        return ()
    issue, body = tool_evidence.unpack(
        reply.get("content"), params, req["id"], _JQ, require_echo=True
    )
    if issue or not (data := query_review._object(body)):
        return ()
    if (
        query_review._classify("jq", params, data) != "nonempty"
        or data["scope"]["api_version"] != "v1"
        or data["stderr"] is not None
        or data["total_items_processed"] != data["matches_found"]
    ):
        return ()
    return tuple(pod for row in data["results"] if (pod := _deleted(row, shape)))


def previous(messages, issued):
    """Called after inventory validation. Only previously returned messages are evidence."""
    requests, latest = {}, {}
    for message in messages[:-1]:
        if message["role"] == "assistant":
            for req in message.get("tool_calls") or ():
                if req["function"]["name"] == _JQ:
                    requests[req["id"]] = req
        elif message["role"] == "tool" and message.get("name") == _JQ:
            cid = message["tool_call_id"]
            if cid in requests:
                for pod in _events(requests[cid], message):
                    latest[pod] = issued[cid]
    return latest


def not_found(call, request, reply):
    """Bind only a specific kubectl NotFound receipt. No generic return-code exception."""
    try:
        fn = request["function"]
        if fn["name"] != _LOG or not query_arguments.receipt_consistent(
            call, request, reply
        ):
            return False
        params = holmes_io.parse_object(fn["arguments"])
        pod = target(params)
        saved = call["result"]
        if not pod or not tool_evidence.parameters_match(_LOG, params, saved["params"]):
            return False
        error = f'error: error from server (NotFound): pods "{pod}" not found in namespace "{_NS}"'
        issue, body = tool_evidence.unpack(
            reply["content"], params, request["id"], _LOG, require_echo=True
        )
        return (
            issue is None
            and body == error + ":\n\n"
            and saved.get("error") == error
            and saved.get("data") in (None, "")
            and saved.get("status") == "error"
            and saved.get("return_code") == 1
            and all(
                part.get("status", "error") == "error"
                and part.get("error") in (None, "", error)
                and (
                    part.get("return_code") is None
                    or (type(part["return_code"]) is int and part["return_code"] == 1)
                )
                for part in (call, saved, reply)
            )
        )
    except _INVALID:
        return False
