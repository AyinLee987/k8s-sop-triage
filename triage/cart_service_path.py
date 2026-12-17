"""Trace the first unambiguous GET /cart caller through the later Service and slice reads.

Use only issued prefixes for decisions. Archive IDs locate the evidence, never
supply missing tool results. No query, request ID or log line enters the note.
"""

from __future__ import annotations

from triage import (
    cart_decision_review,
    cart_request_review,
    cart_service_assist,
    cart_slice_draft,
    cart_slice_fields,
    endpoint_overlap,
    holmes_io,
    query_arguments,
    service_decision,
    service_projection,
    service_requirements,
    service_targets,
    tool_coach,
    turn_replay,
)

_RPC = {name: rpc for rpc, name in cart_slice_fields.SERVICES.items()}
_NEED = {
    "both": "需要核对 Service 与 EndpointSlice",
    "slice": "仍需核对 EndpointSlice",
    "service": "仍需核对 Service",
    "review_partial": "部分就绪成员的切片端口无法核实",
    "review_port_values": "已读取端口字段，当前快照缺少可核实的完整值",
    "review_members": "缺少带地址且明确就绪的成员",
    "review_difference": "就绪切片端口与清单有差异",
    "review_mapping": "先复核 Service 的端口配置",
    "conflict": "观测相互冲突，先核对时间与版本",
    "matched": "目标端口与就绪成员的切片端口吻合",
}
_STOP = {
    "changed": "后续请求记录与原调用依据发生冲突，停止沿用原目标",
    "unverified": "可见回包与归档未能核对，保留此前记录",
}


def _bindings(raw, trace, messages, replay):
    archive = {c["tool_call_id"]: (n, c) for n, c in enumerate(raw["tool_calls"], 1)}
    verified = {row["call"] for row, _, valid in service_targets._pages(raw, trace, replay) if valid}
    numbers, queries, blocked = {}, {}, []
    for pos, req, reply in tool_coach._arrivals(messages, latest_only=False):
        number, saved = archive[req["id"]]
        issued = pos["issued"]
        numbers[issued] = number
        if cart_request_review._page(req, reply) and not cart_decision_review._confirmed(saved, req, reply):
            blocked.append(pos["visible_from"])
        if number in verified and query_arguments.receipt_consistent(saved, req, reply):
            queries[issued] = req, reply
    return numbers, queries, min(blocked, default=None)


def _retained(history, route):
    index = cart_request_review.review(history)
    references = {
        (ref["issued"], ref["error_line"], ref["completion_line"])
        for row in index["requests"]
        for ref in row["references"]
        if ref.get("rpc") == _RPC[route.service]
    }
    return all((w.issued, w.error_line, w.completion_line) in references for w in route.witnesses)


def _observation(history, name, numbers, queries):
    plan = service_decision.preview(history, name, budget=0)
    if not plan:
        return None
    info = plan.summary
    state = {k: info[k] for k in ("need", "selector", "mapping", "target_ready")}
    if "ready_ports" in info:
        state["ready_ports"] = info["ready_ports"]
    selected = set()
    for side, events in info["evidence"].items():
        state[side] = []
        for pos in events:
            issued = pos["issued"]
            if issued not in queries:
                return None
            state[side].append(numbers[issued])
            if side == "service":
                params, data = service_projection.visible_jq(*queries[issued])
                selected.update(
                    item["selected_app"]
                    for item, _ in service_projection._comparisons(params, data)
                    if item["service"] == name
                )
    if selected:
        state.update(selected=sorted(selected), expected=service_projection.expected_app(name))
    basis = info["slice_basis"]
    if basis is not None:
        params, _ = service_projection.visible_jq(*queries[basis])
        shape, *_ = endpoint_overlap._member_plan(params["jq_expr"])
        missing = service_requirements.missing_fields(shape)
        if shape.port_service and shape.port_service != name:
            missing = sorted(service_requirements._FIELDS)
        state.update(basis=numbers[basis], missing=missing)
    return state


def _draft(messages, route, turn, numbers):
    draft = cart_slice_draft.prepare(messages, target_only=True)
    if draft.state != "ready" or cart_slice_draft._target(messages[:-1]) != route.service:
        return None
    (offset,) = draft.positions
    prior = sum(len(m.get("tool_calls") or []) for m in messages[:-1] if m["role"] == "assistant")
    return {"turn": turn, "call": numbers[prior + offset], "position": offset}


def _path(messages, cuts, start, route, numbers, queries, blocked):
    sources = [
        {"call": numbers[w.issued], "error_line": w.error_line, "completion_line": w.completion_line}
        for w in route.witnesses
    ]
    note = {"rpc": _RPC[route.service], "decision": start, "sources": sources, "steps": []}
    previous = None
    for turn in range(start, len(cuts) + 1):
        cut = cuts[turn - 1]
        history = messages[:cut]
        if blocked is not None and blocked <= turn:
            note["stop"] = {"turn": turn, "reason": "unverified"}
            break
        if not _retained(history, route):
            note["stop"] = {"turn": turn, "reason": "changed"}
            break
        state = _observation(history, route.service, numbers, queries)
        if state is None:
            note["stop"] = {"turn": turn, "reason": "unverified"}
            break
        if previous != state:
            note["steps"].append({"turn": turn, **state})
            previous = state
        if "draft" not in note and (draft := _draft(messages[: cut + 1], route, turn, numbers)):
            note["draft"] = draft
    return note if note["steps"] else None


def inspect(raw, trace):
    """Record one path per investigation. A later contradiction freezes the earlier comparison."""
    try:
        messages = holmes_io.evidence_history(raw)
        if not messages or messages[-1].get("tool_calls"):
            return None
        cuts = [i for i, m in enumerate(messages) if m["role"] == "assistant"]
        for turn, cut in enumerate(cuts, 1):
            if not cut or messages[cut - 1]["role"] != "tool":
                continue
            route = cart_service_assist.select(messages[:cut])
            if route.state != "selected":
                continue
            replay = turn_replay.project(raw, trace)
            if not replay["available"]:
                return None
            bindings = _bindings(raw, trace, messages, replay)
            return _path(messages, cuts, turn, route, *bindings)
    except cart_request_review._INVALID:
        return None
    return None


def _summary(state):
    parts = [_NEED[state["need"]]]
    if state["selector"] == "different":
        parts.insert(0, f"选择器选中 {state['selected'][0]}，清单期望 {state['expected']}")
    if state["selector"] == "conflict":
        parts.insert(0, "选择器先后出现多个取值")
    if ports := state.get("ready_ports"):
        parts.append(
            f"带地址的就绪成员共 {ports['members']} 条，匹配 {ports['matched']} 条，"
            f"不匹配 {ports['different']} 条，待查 {ports['unresolved']} 条"
        )
    if state.get("missing"):
        fields = "、".join(state["missing"])
        parts.append(f"调用 #{state['basis']} 未提取切片层的 {fields}")
    return "，".join(parts)


def _calls(indices):
    return "、".join(f"#{i}" for i in indices) or "未见"


def markdown(note):
    witness = note["sources"][0]
    lines = [
        "## 购物车下游服务的证据链",
        "",
        (
            f"第 {note['decision']} 轮前，{len(note['sources'])} 笔新配对的失败请求指向 `{note['rpc']}`。"
            f"首笔见调用 #{witness['call']} 的错误行 {witness['error_line']} 和完成行 {witness['completion_line']}。"
        ),
        "",
        "| 首次可见轮 | Service 调用 | 切片调用 | 当时能判断什么 |",
        "| ---: | --- | --- | --- |",
    ]
    for state in note["steps"]:
        lines.append(
            f"| {state['turn']} | {_calls(state['service'])} | {_calls(state['slice'])} | {_summary(state)} |"
        )
    latest = note["steps"][-1]
    if latest["selector"] == "different" and "stop" not in note:
        lines.extend(["", "优先复核选择器和生效版本，再检查就绪后端的目标引用与地址。端口相同也可能选错应用。"])
    if draft := note.get("draft"):
        lines.extend(
            [
                "",
                (
                    f"第 {draft['turn']} 轮发出前，调用 #{draft['call']}（本批第 {draft['position']} 条）可保留原成员，"
                    "只为目标服务从切片自身的 `.ports` 提取名称、协议和端口号。此处仅预览，未执行改稿。"
                ),
            ]
        )
    if stop := note.get("stop"):
        lines.extend(["", f"第 {stop['turn']} 轮前，{_STOP[stop['reason']]}。"])
    lines.extend(
        ["", "调用号按归档编号。表中只列证据变化。配置核对无法确认这次请求到达的进程或是否进入业务方法。", ""]
    )
    return "\n".join(lines)
