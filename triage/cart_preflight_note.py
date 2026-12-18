"""Private, prefix-only notes for cart-recovery eligibility and conditional read budgets."""

from __future__ import annotations

from collections import Counter

from triage import (
    cart_decision,
    cart_decision_review,
    cart_hint_recovery,
    cart_recovery_assist,
    cart_request_review,
    cart_slice_fields,
    holmes_io,
    service_decision,
    tool_coach,
    turn_replay,
)

_SERVICES = tuple(cart_slice_fields.SERVICES.values())


def _require(ok):
    if not ok:
        raise ValueError("unverified preflight evidence")


def scenarios(prefix, turn, bindings):
    arrivals = tool_coach._arrivals(prefix, latest_only=False)
    used = {}
    for pos, req, reply in arrivals:
        if cart_request_review._page(req, reply, fill_log_default=True):
            _require(cart_decision_review._confirmed(bindings[req["id"]], req, reply))
        used[pos["issued"]] = req, reply
    rows = cart_request_review.review(prefix)["requests"]
    out = {}
    for name in _SERVICES:
        counts = Counter()
        for row in rows:
            if cart_slice_fields.SERVICES.get(row["outcome"]) != name:
                continue
            first = min(r["turn"] for r in row["references"] if "rpc" in r)
            counts["prior_pairs" if first < turn else "same_batch_pairs"] += 1
        plan = service_decision.preview(prefix, name, budget=2)
        _require(plan is not None)
        state = plan.summary
        _require(not state["pending"])
        for side, refs in state["evidence"].items():
            for ref in refs:
                req, reply = used[ref["issued"]]
                _require(cart_decision_review._confirmed(bindings[req["id"]], req, reply))
            counts[side + "_observations"] += len(refs)
        fresh = service_decision.preview(prefix, name, budget=2, since_turn=turn + 1)
        _require(fresh is not None)
        # A what-if boundary, not a claim of a deployment or elapsed time.
        counts.update(
            if_new_window_reads=len(fresh.queries),
            if_new_window_blocked=len(fresh.summary["window"]["blocked_by_prior"]),
            matching_selector=int(state["selector"] == "matches"),
            mapping_verified=int(state["mapping"] == "verified"),
            different_selector=int(state["selector"] == "different"),
            checked_ports=int(state["need"] == "matched"),
            prior_pair_seen=int(counts["prior_pairs"] > 0),
            any_pair_seen=int(counts["prior_pairs"] + counts["same_batch_pairs"] > 0),
            service_read=int("service" in state["selected"]),
            slice_read=int("slice" in state["selected"]),
            additional_reads=len(plan.queries),
        )
        out[name] = counts
    return out


def _row(prefix, turn, archive, bindings):
    plan = cart_decision.preview(prefix, budget=1)
    if not plan:
        return None
    n = plan.summary["targets"]
    row = {"decision": turn + 1, "targets": n, "proposed": plan.summary["covered"], "selected": 0, "pending": n}
    if not plan.queries:
        return {**row, "state": "idle"}
    (draft,) = plan.queries
    ((_, req, reply),) = [r for r in tool_coach._arrivals(prefix) if r[0]["issued"] == draft.issued]
    if not cart_decision_review._confirmed(bindings[req["id"]], req, reply):
        return None
    row.update(call=archive[req["id"]], lines=list(draft.completion_lines))
    params, body, _, _ = cart_request_review._page(req, reply)
    if cart_hint_recovery._clock(params, body) is None:
        return {**row, "state": "window"}
    check = cart_recovery_assist.preview(prefix, budget=3)
    row["state"] = check.state
    if check.state != "ready":
        return row
    _require((check.targets, check.selected) == (n, row["proposed"]))
    try:
        options = scenarios(prefix, turn, bindings)
    except cart_request_review._INVALID:
        return {**row, "state": "unverified"}
    row.update(selected=check.selected, pending=check.pending, if_selected=options)
    return row


def inspect(raw, trace):
    """Use the archive only to verify already visible pages and label the source."""
    try:
        messages = holmes_io.evidence_history(raw)
        if not messages or messages[-1].get("tool_calls") or not turn_replay.project(raw, trace)["available"]:
            return None
        archive = {c["tool_call_id"]: i for i, c in enumerate(raw["tool_calls"], 1)}
        bindings = {c["tool_call_id"]: c for c in raw["tool_calls"]}
        _require(len(bindings) == len(raw["tool_calls"]))
        rows = []
        turn = 0
        for i, msg in enumerate(messages):
            if msg["role"] != "assistant":
                continue
            if i and messages[i - 1]["role"] == "tool":
                row = _row(messages[:i], turn, archive, bindings)
                if row:
                    rows.append(row)
            turn += 1
        if rows:
            return {"version": 1, "decisions": rows}
    except cart_request_review._INVALID:
        return None


_HOLD = {
    "window": "先核实已结束的固定时间窗。保留提示，不能直接补查。",
    "idle": "本轮没有可新增的请求。请检查行数上限及是否已发过同一查询。",
    "unverified": "可见证据与归档未能核对。请先核查记录。",
    "invalid": "会话、来源或时序检查未通过。请先核查原始回包。",
}


def _table(options):
    rows = [
        "",
        "如果补查明确指向单一服务，可按下表估算额外工具调用数。每行均含一次补查日志，只选其中一行。",
        "",
        "| 假设补查指向 | 已有同页调用依据 | 沿用观测还需核对 | 合计 | 从下一轮重新核对 |",
        "| --- | --- | --- | ---: | ---: |",
    ]
    for name in _SERVICES:
        r = options[name]
        witness = "有" if r["any_pair_seen"] else "未见"
        sides = [
            label for key, label in (("service_read", "Service"), ("slice_read", "EndpointSlice")) if r[key]
        ]
        reads = "、".join(sides) or "无新增读取"
        later = "重复查询受限" if r["if_new_window_blocked"] else f"{1 + r['if_new_window_reads']} 次"
        rows.append(f"| {name} | {witness} | {reads} | {1 + r['additional_reads']} 次 | {later} |")
    rows.extend(
        [
            "",
            "沿用旧配置会混合不同批次的证据。若发生变更，应核实配置版本和时间。无新增读取也可能是重复请求受限。",
            "",
        ]
    )
    return rows


def markdown(note):
    lines = [
        "## 购物车补查预检",
        "",
        "仅使用当轮已经收到的回包。各轮可能涉及同一请求，不能相加。没有执行查询或更改调查结论。",
        "",
    ]
    for row in note["decisions"]:
        lines.append(
            f"**第 {row['decision']} 轮前**　{row['targets']} 笔缺口，首条草案覆盖 {row['proposed']} 笔，预检可查 {row['selected']} 笔，另有 {row['pending']} 笔待查。"
        )
        if "call" in row:
            locations = "、".join(map(str, row["lines"]))
            lines.extend(["", f"草案来源为归档调用 #{row['call']} 的第 {locations} 行。"])
        if row["state"] == "ready":
            lines.extend(_table(row["if_selected"]))
        else:
            lines.extend(["", _HOLD[row["state"]], ""])
    return "\n".join(lines)
