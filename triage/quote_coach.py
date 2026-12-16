"""Offer the next evidence check after a visible GetQuote Unimplemented response.

Call at a decision boundary with the message prefix only. No archived
diagnosis, saved tool output, evaluation labels or installation required.
"""

from __future__ import annotations

from triage import (
    cart_request_review,
    endpoint_overlap,
    query_arguments,
    query_review,
    service_projection,
    tool_coach,
    turn_replay,
)

_SERVICE = "shippingservice"
_RPC = _SERVICE + ".GetQuote"
_INVALID = (KeyError, ValueError, TypeError, IndexError, AttributeError, OverflowError, RecursionError)


def _configuration(position, req, reply):
    fn = req["function"]
    name = fn["name"]
    if name != "kubernetes_jq_query" or reply.get("name") != name:
        return None
    if not query_arguments._unambiguous(req, reply) or any(
        x.get("images") not in (None, []) or x.get("data") not in (None, "") for x in (req, fn, reply)
    ):
        return None
    params = query_review._object(fn["arguments"])
    state, body = turn_replay.visible_body(params, reply, name)
    if state != "verified" or reply.get("status", "success") != "success":
        return None
    data = query_review._object(body)
    if view := service_projection.summarize(params, data):
        for item in view["items"]:
            if item["service"] == _SERVICE:
                return "selector", {**position, "app": item["selected_app"], "ports": item["ports"]}
    if page := endpoint_overlap.summarize(params, data):
        pairs = []
        for pair in page["pairs"]:
            if _SERVICE in pair["services"] and not pair["expected_same_app"] and pair["shared_targets"]:
                peer = next(s for s in pair["services"] if s != _SERVICE)
                pairs.append({**position, "peer": peer, "shared": pair["shared_targets"]})
        if pairs:
            return "shared", pairs
    return None


def _callers(arrivals):
    # Keep a single example per page after checking all currently visible
    # identities. A conflicting example must not displace a valid second pair.
    examples = {}
    for row in cart_request_review._index(arrivals)["requests"]:
        if row["outcome"] != _RPC or row["code"] != "Unimplemented":
            continue
        for ref in row["references"]:
            if "rpc" not in ref:
                continue
            previous = examples.get(ref["issued"])
            if previous is None or previous["completion_line"] > ref["completion_line"]:
                examples[ref["issued"]] = {k: v for k, v in ref.items() if k not in ("rpc", "code")}
    return list(examples.values())


def _inspect(messages):
    if not messages or messages[-1].get("role") != "tool":
        return None
    arrivals = tool_coach._arrivals(messages, latest_only=False)
    current = max(pos["visible_from"] for pos, _, _ in arrivals)
    facts = {"caller": _callers(arrivals), "selector": [], "shared": []}
    for pos, req, reply in arrivals:
        try:
            item = _configuration(pos, req, reply)
        except _INVALID:
            continue
        if item:
            key, value = item
            facts[key].extend(value if key == "shared" else [value])
    if not facts["caller"] or not any(
        f["visible_from"] == current for values in facts.values() for f in values
    ):
        return None
    for group in facts.values():
        group.sort(key=lambda f: (f["visible_from"], f["issued"]))
    apps = {v["app"] for v in facts["selector"]}
    # Even mutually consistent snapshots do not identify the receiver of
    # the failed request. Do not infer it from matching port numbers either.
    if len(apps) > 1:
        action = "versions"
    elif not apps:
        action = "configuration"
    else:
        action = "receiver"
    return {
        "decision": current,
        "action": action,
        "receiver": "unknown",
        "method_entry": "unknown",
        **facts,
    }


def advise(messages):
    """An optional private review. Numbers follow request issue order, not archive order."""
    try:
        return _inspect(messages)
    except _INVALID:
        return None


def describe(note):
    if not note:
        return ""
    first = note["caller"][0]
    parts = [
        f"第 {first['visible_from']} 轮可见的请求 #{first['issued']} 中，第 {first['error_line']}、{first['completion_line']} 行显示前端调用配送 GetQuote 收到 Unimplemented，查看购物车返回 500。"
    ]
    for item in note["selector"]:
        ports = "，端口字段与清单相符" if item["ports"] == "matches" else ""
        parts.append(f"请求 #{item['issued']} 返回的配送选择器为 {item['app']}{ports}。")
    for row in note["shared"]:
        parts.append(f"请求 #{row['issued']} 中配送与 {row['peer']} 有 {row['shared']} 个共同就绪目标。")
    parts.append(
        {
            "versions": "多次查询的选择器不一致。先核对查询时的配置版本及生效时间。",
            "configuration": "先核对配送 Service 的选择器、端口和当时的就绪目标。",
            "receiver": "按这次失败的请求核对原连接到达的进程、该进程注册的服务以及报价方法入口。",
        }[note["action"]]
    )
    parts.append("实际接收端和方法是否执行仍未知。新连接成功也不能证明原连接到达同一实例。")
    return "".join(parts)
