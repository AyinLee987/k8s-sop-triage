"""Check recommendation evidence before a decision, using only verified visible replies.

A matching deployment tag permits a conditional source-code explanation.
It cannot certify the binary, identify individual RPCs or assign their latency.
"""

from __future__ import annotations

from itertools import product

from triage import (
    catalog_scope,
    dispatch_review,
    holmes_io,
    log_funnel,
    log_pages,
    log_preview,
    log_stages,
    query_review,
    recommendation_match,
    recommendation_review,
    tool_coach,
    turn_replay,
)

_REC = catalog_scope._REC
_TABLE = "kubernetes_tabular_query"
_LOG = "fetch_pod_logs"
_INVALID = (*dispatch_review._INVALID, ArithmeticError)


def _response(req, reply):
    name = req["function"]["name"]
    params = query_review._object(req["function"]["arguments"])
    state, body = turn_replay.visible_body(params, reply, name)
    if state == "verified" and len(body) <= 1_000_000:
        return params, body


def _images(arrivals):
    image = None
    seen = {}
    for pos, req, reply in arrivals:
        if req["function"]["name"] != _TABLE or not (source := _response(req, reply)):
            continue
        args, body = source
        if not query_review._valid_query("table", args) or args["kind"] != "pods":
            continue
        data = query_review._object(body)
        if query_review._classify("table", args, data) != "nonempty":
            continue
        pair = catalog_scope._version_rows(args, body, aliases=True)
        if pair is False:
            return None
        if not pair:
            continue
        # An incomplete or filtered table can contradict, never establish, the pair.
        if any(seen.setdefault(service, pod) != pod for service, pod in pair.items()):
            return None
        if len(pair) != 2 or any(args[k] for k in ("filter_pattern", "field_selector", "label_selector")):
            continue
        if image is None and catalog_scope._version(args, body) == pair:
            image = pair, pos
    return image


def _page(req, reply, pods):
    if req["function"]["name"] != _LOG or not (source := _response(req, reply)):
        return None
    params, body = source
    service = log_stages._scope(params)
    if service not in pods or params["pod_name"] != pods[service]:
        return None
    counts = log_funnel.visible_totals(params, body)
    if not counts or counts["multiple_containers"]:
        return None
    text, footer = log_preview.split_output(body.replace("\r\n", "\n").lstrip("\n"))
    pod = pods[service]
    for raw in text.splitlines():
        line = raw.removeprefix(pod + "/server: ")
        if line.lstrip().startswith("{") and holmes_io.parse_object(line).get("hostname", pod) != pod:
            return None
    rows = recommendation_review._read(text, pod, service)
    if not rows:
        return None
    first = min(r[0] for r in rows)
    last = max(r[2 if service == "frontend" else 0] for r in rows)
    if not log_pages.times_fit(params, footer, first, last):
        return None
    return service, rows, counts["shown"], counts["available"] - counts["shown"]


def _evidence(messages):
    turn, _ = dispatch_review._inventory(messages, complete=True)
    # A new question or completed answer separates investigations. Preserve
    # global turn/call coordinates for any following evidence.
    boundary = 0
    for message in reversed(messages):
        if message["role"] == "tool":
            continue
        if message["role"] != "assistant" or not message.get("tool_calls"):
            break
        boundary += 1
    replies = (m["tool_call_id"] for m in messages if m["role"] == "tool")
    returned = {cid: i for i, cid in enumerate(replies, 1)}
    arrivals = [
        ({**pos, "returned": returned[req["id"]]}, req, reply)
        for pos, req, reply in tool_coach._arrivals(messages, latest_only=False)
        if pos["turn"] > turn - boundary
    ]
    if not (image := _images(arrivals)):
        return None
    pods, table = image
    pages = {k: [] for k in pods}
    for pos, req, reply in arrivals:
        try:
            page = _page(req, reply, pods)
        except _INVALID:
            continue
        if not page:
            continue
        service, rows, shown, omitted = page
        ref = {**pos, "shown": shown, "omitted": omitted}
        pages[service].append((ref, rows))
    if not pages[_REC] or len(pages[_REC]) > 64:
        return None
    return turn + 1, pods, table, pages


def _route(table, pages):
    front, rec = pages["frontend"], pages[_REC]
    if len(front) * len(rec) > 32:
        return None
    candidates = sorted(
        product(front, rec),
        key=lambda p: (
            max(table["visible_from"], p[0][0]["visible_from"], p[1][0]["visible_from"]),
            p[0][0]["issued"],
            p[1][0]["issued"],
        ),
    )
    for (fe, http), (ref, lists) in candidates:
        if not (counter := recommendation_match.counterexample(http, lists)):
            continue
        return {
            "frontend": fe,
            "lists": ref,
            "visible_from": max(table["visible_from"], fe["visible_from"], ref["visible_from"]),
            "products": counter["complete_http"],
            "singletons": counter["singletons"],
            "interior": counter["views"][0]["interior"],
        }


def _context(turn, table, pages):
    ref, rows = pages[_REC][0]
    lengths = [len(ids) for _, ids in rows]
    result = {
        "decision": turn,
        "image": table,
        "lists": ref,
        "source_tag": catalog_scope._VERSION,
        "width": [min(lengths), max(lengths)],
        "visible_from": max(table["visible_from"], ref["visible_from"]),
    }
    if route := _route(table, pages):
        result["route"] = route
    return result


def context(messages):
    """Earliest image/list context and possible product-page counterexample in a complete prefix."""
    try:
        if not (evidence := _evidence(messages)):
            return None
        turn, _, table, pages = evidence
        return _context(turn, table, pages)
    except _INVALID:
        return None


def describe(note):
    if not note:
        return ""
    lines = [
        f"镜像表见调用 #{note['image']['issued']}，推荐列表见调用 #{note['lists']['issued']}。",
        f"若实际版本与 {catalog_scope._VERSION} 源码一致，推荐服务用 ListProducts 取列表，frontend 收到推荐编号后才逐件调用 GetProduct，遇错可能提前停止。",
        "输出编号数不能用作输入请求数，也不能据此拆分耗时。",
    ]
    if route := note.get("route"):
        lines.append(
            f"商品页调用 #{route['frontend']['issued']} 与推荐页调用 #{route['lists']['issued']} 可作时间对照。时钟和日志覆盖范围仍需核实，不能按时间认定同一请求。"
        )
    return "".join(lines)
