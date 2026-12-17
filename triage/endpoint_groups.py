"""Group failures with the same field needs in one completed Holmes trace.

Only for local review. Time and selection are separate: a matching projection
already in flight is not a response to an error, and no earlier reply proves
that the objects still exist. Never union fields across replies.
"""

from __future__ import annotations

from triage import (
    endpoint_port_fields,
    endpoint_retry,
    holmes_io,
    tool_followup,
    tool_localization,
    trajectory,
)

_INVALID = (ValueError, KeyError, IndexError, TypeError, AttributeError, RecursionError, OverflowError)


def _require(ok):
    if not ok:
        raise ValueError("unverified endpoint review")


def _when(error, page):
    if page["turn"] >= error["visible_from"]:
        return "later"
    if page["visible_from"] < error["visible_from"]:
        return "prior"
    if page["visible_from"] == error["visible_from"]:
        return "together"
    return "in_flight"


def _scope(action):
    _require(action.shape is not None and action.selection is not None)
    return action.scope, action.selection


def _pages(number, targets, inputs, source, *, detailed=False):
    _, observations, plans, responses, originals = inputs
    scope = _scope(source[number])
    pages = []
    for other, (params, data) in responses.items():
        candidate = source[other]
        result = observations[other]
        lookup = endpoint_port_fields.witness if detailed else tool_followup._witness
        evidence = lookup(
            targets,
            params,
            data,
            result,
            plans.get(number),
            originals.get(number),
            matching=candidate.shape is not None and _scope(candidate) == scope,
        )
        if evidence:
            fields, ready, _ = evidence
            pages.append((result["visible_from"], candidate.turn, other, tuple(fields), ready))
    return tuple(sorted(pages))


def _summarize(targets, pages, errors):
    ordered = sorted(errors, key=lambda h: (h["turn"], h["call"]))
    sources = [{k: h[k] for k in ("call", "turn", "visible_from")} for h in ordered]
    receipts = []
    for visible, turn, number, fields, ready in pages:
        item = {
            "call": number,
            "turn": turn,
            "visible_from": visible,
            "fields": list(fields),
            "missing": [k for k in targets if k not in fields],
            "ready_label": ready,
        }
        item["timing"] = [{"error": e["call"], "relation": _when(e, item)} for e in sources]
        receipts.append(item)
    complete = [p for p in receipts if not p["missing"]]
    return {
        "targets": list(targets),
        "errors": sources,
        "pages": receipts,
        "coverage": "single_page" if complete else "partial" if pages else "none",
        "first_full": [p["call"] for p in tool_localization._first(complete, "visible_from")],
    }


def _groups(raw, rows, *, detailed=False):
    errors = [row for row in rows if row["code"] in ("jq_index", "jq_iterate")]
    if not errors:
        return []
    messages = holmes_io.evidence_history(raw)
    requests, replies = holmes_io.completed_tools(messages)
    data = tool_followup._endpoints(raw, trajectory.review(raw), messages, requests, replies)
    source = {
        n: endpoint_retry._request(requests[raw["tool_calls"][n - 1]["tool_call_id"]], n, step["turn"])
        for n, step in data[0].items()
    }
    groups = {}
    for row in errors:
        n = row["call"]
        targets = tuple(row["targets"])
        pages = _pages(n, targets, data, source)
        # The later arm must reproduce exactly the previous independent
        # follow-up audit. It alone contributes to the legacy counts.
        later = {call: list(fields) for _, turn, call, fields, _ in pages if turn >= row["visible_from"]}
        _require(later == {p["call"]: p["fields"] for p in row["followups"]})
        if detailed:
            targets = endpoint_port_fields.targets(source[n].shape, targets)
            pages = _pages(n, targets, data, source, detailed=True)
        # If only one original is eligible for a special binding, never
        # silently transfer that witness to a different projection.
        groups.setdefault((_scope(source[n]), targets, pages), []).append(row)
    return [_summarize(targets, pages, hits) for (_, targets, pages), hits in groups.items()]


def inspect(raw, *, detailed=False):
    """No selectors or tool data leave the per-trace review."""
    try:
        _require(type(detailed) is bool)
        report = tool_followup.audit(raw)
        return {"state": report["state"], "groups": _groups(raw, report["rows"], detailed=detailed)}
    except _INVALID:
        return {"state": "abstain", "groups": []}


_FIELDS = {
    "addresses": "地址",
    "ports": "端口",
    "port_record": "原始端口对象",
    "port_number": "端口号",
    "port_name": "端口名",
    "protocol": "传输协议",
    "app_protocol": "应用协议",
}
_TIMING = {
    "prior": "之前已看到",
    "together": "同轮看到",
    "in_flight": "之前已发出，之后才看到",
    "later": "之后才发出",
}


def local_review(raw, checklist):
    """Include both denominators locally, using a single frozen list of source errors."""
    if checklist["state"] != "ready":
        return None
    try:
        broad, requested = (_groups(raw, checklist["rows"], detailed=mode) for mode in (False, True))
        _require(broad and requested)
        calls = [sorted(e["call"] for g in groups for e in g["errors"]) for groups in (broad, requested)]
        _require(calls[0] == calls[1] and len(set(calls[0])) == len(calls[0]))
        return {"state": "ready", "groups": broad, "requested": requested}
    except _INVALID:
        return None


def _numbers(numbers):
    return "、".join(f"#{n}" for n in numbers)


def _names(fields):
    names = [_FIELDS[f] for f in fields]
    return "、".join(names[:-1]) + "和" + names[-1] if len(names) > 1 else names[0]


def _next(group):
    if group["first_full"]:
        return f"先看 {_numbers(group['first_full'])}，单份回包里有{_names(group['targets'])}。"
    if not group["pages"]:
        return f"未核实到{_names(group['targets'])}，先确认还需查哪些对象。"
    missing = [k for k in group["targets"] if all(k in page["missing"] for page in group["pages"])]
    if missing:
        return f"仍缺{_names(missing)}，核对时要保留同一切片的对应关系。"
    return "各页分别有部分字段，仍需在同一份回包核对，不能拼接。"


def markdown(view):
    """Only render verified, typed coordinates and fixed field names."""
    if view["state"] != "ready" or not view["groups"]:
        return ""
    lines = [
        "## 按目标核对 EndpointSlice 查询",
        "",
        "先看同一页是否有所需字段，再核对目标对象和时间。旧回包不能证明当前状态，字段齐全也不能证明流量到达。",
        "",
    ]
    pages = {}
    groups = view.get("requested", view["groups"])
    if "requested" in view:
        lines.extend(
            [
                f"按地址和数字端口合计 {len(view['groups'])} 组。按原查询所取的具体字段核对如下，共 {len(groups)} 组。",
                "",
            ]
        )
    for group in groups:
        errors = group["errors"]
        calls = _numbers(e["call"] for e in errors)
        lines.append(f"- **{calls}**　核对{_names(group['targets'])}。{_next(group)}")
        lines.append(
            "  - "
            + "，".join(
                f"#{e['call']} 第 {e['turn']} 轮发出、第 {e['visible_from']} 轮见到报错" for e in errors
            )
            + "。"
        )
        for page in group["pages"]:
            pages.setdefault(page["call"], []).append((calls, page))
    if pages:
        lines.extend(["", "**可对照的回包**", ""])
    for matches in sorted(
        pages.values(),
        key=lambda entries: (entries[0][1]["visible_from"], entries[0][1]["turn"], entries[0][1]["call"]),
    ):
        _, first = matches[0]
        references = _numbers(t["error"] for _, page in matches for t in page["timing"])
        ready = "ready 别名不能证明已筛选就绪端点。" if any(p["ready_label"] for _, p in matches) else ""
        lines.append(
            f"- 回包 #{first['call']} 第 {first['turn']} 轮发出、第 {first['visible_from']} 轮可见。"
            + f"可对照 **{references}**。{ready}"
        )
        for calls, page in matches:
            relation = []
            for kind, text in _TIMING.items():
                linked = [entry["error"] for entry in page["timing"] if entry["relation"] == kind]
                if linked:
                    relation.append(
                        f"与 {_numbers(linked)} 的报错{text}"
                        if kind == "together"
                        else f"在 {_numbers(linked)} 的报错{text}"
                    )
            missing = "，缺" + _names(page["missing"]) if page["missing"] else ""
            lines.append(
                f"  - 对照 {calls}，有{_names(page['fields'])}{missing}。" + "。".join(relation) + "。"
            )
    return "\n".join(lines) + "\n"
