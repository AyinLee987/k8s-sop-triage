"""Review an exact Pod name in earlier Event results without assuming its current identity."""

from __future__ import annotations

import re

from triage import (
    container_projection,
    holmes_io,
    log_time,
    query_arguments,
    query_review,
    tool_evidence,
)

_LOG = "fetch_pod_logs"
_JQ = "kubernetes_jq_query"
_NS = "boutique"
_POD = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_NAME_PARTS = re.compile(r"([a-z0-9]+(?:-[a-z0-9]+)*)-([a-z0-9]{6,10})-([a-z0-9]{5})")
_NAME_ADVICE = (
    "先前的 Pod 清单没有这个全名。有一条记录的前缀和尾码相同，中间一段多一两个字符。"
    "可能是抄写差异，也可能是另一实例。请重新核对目标的全名与 UID，不要自动替换。"
)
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
    return tuple(
        pod for row in _rows(req, reply, params) if (pod := _deleted(row, shape))
    )


def _rows(req, reply, params):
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
    return data["results"]


def _pod_names(req, reply, params):
    if (
        req["function"]["name"] != _JQ
        or params["kind"].lower() != "pods"
        or params.get("namespace") != _NS
    ):
        return ()
    try:
        fields = container_projection.named_fields(params.get("jq_expr"))
    except (ValueError, StopIteration):
        return ()
    if "namespace" in fields and fields["namespace"] != ".metadata.namespace":
        return ()
    names = set()
    for row in _rows(req, reply, params):
        if (
            not isinstance(row, dict)
            or row.keys() != fields.keys()
            or row.get("namespace", _NS) != _NS
        ):
            return ()
        name = row["name"]
        if not isinstance(name, str) or not _POD.fullmatch(name) or name in names:
            return ()
        # The jq output keys are chosen by the caller. Validate every alias of
        # either identity field, not just fields literally called name or namespace.
        for alias, path in fields.items():
            if path == ".metadata.namespace" and row[alias] != _NS:
                return ()
            if path == ".metadata.name" and row[alias] != name:
                return ()
            if path == ".metadata":
                meta = row[alias]
                if (
                    not isinstance(meta, dict)
                    or meta.get("namespace") != _NS
                    or meta.get("name") != name
                ):
                    return ()
        names.add(name)
    return names


def _longer_name(pod, names):
    """Exactly one compatible prefix and suffix. Match only a short contiguous omission."""
    if not names or pod in names or not (parts := _NAME_PARTS.fullmatch(pod)):
        return None
    prefix, middle, suffix = parts.groups()
    peers = [
        name
        for name in names
        if name.startswith(prefix + "-") and name.endswith("-" + suffix)
    ]
    if (
        len(peers) != 1
        or not (other := _NAME_PARTS.fullmatch(peers[0]))
        or other[1] != prefix
    ):
        return None
    original = other[2]
    delta = len(original) - len(middle)
    if delta in (1, 2) and any(
        original[:i] + original[i + delta :] == middle for i in range(len(middle) + 1)
    ):
        return peers[0]
    return None


def _inventory_request(params):
    if not params or not isinstance(params.get("kind"), str):
        return False
    # A short name or qualification may identify a Pod query but cannot establish
    # a complete inventory on its own. Let it veto an ambiguous comparison.
    names = re.split(r"[./]", params["kind"].strip().lower())
    return any(n in ("pods", "pod", "po") for n in names) and params.get(
        "namespace"
    ) in (_NS, None, "", "*")


def previous(messages, issued):
    """Called after inventory validation. Only previously returned messages are evidence."""
    requests, deleted, lists = {}, {}, []
    for message in messages[:-1]:
        if message["role"] == "assistant":
            for req in message.get("tool_calls") or ():
                if req["function"]["name"] in (_JQ, "kubernetes_tabular_query"):
                    requests[req["id"]] = req
        elif message["role"] == "tool":
            cid = message["tool_call_id"]
            if cid in requests:
                req = requests[cid]
                params = query_review._object(req["function"]["arguments"])
                if _inventory_request(params):
                    lists.append((issued[cid], _pod_names(req, message, params)))
                elif (
                    message.get("name") == _JQ
                    and params
                    and params.get("kind") == "events"
                ):
                    for pod in _events(req, message):
                        deleted.setdefault(pod, set()).add(issued[cid])
    # Bind every source used by the advice and keep its position stable even
    # when earlier requests were dispatched concurrently.
    latest = {
        pod: (sorted(sources), "pod_delete_event", ADVICE)
        for pod, sources in deleted.items()
    }
    if lists:
        # Any ambiguous, filtered or disagreeing inventory vetoes the name hint.
        for req in messages[-1]["tool_calls"]:
            fn = req["function"]
            if fn["name"] != _LOG:
                continue
            pod = target(query_review._object(fn["arguments"]))
            if pod and pod not in latest:
                peers = {_longer_name(pod, names) for _, names in lists}
                if None not in peers and len(peers) == 1:
                    latest[pod] = (
                        sorted(n for n, _ in lists),
                        "pod_name_gap",
                        _NAME_ADVICE,
                    )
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
