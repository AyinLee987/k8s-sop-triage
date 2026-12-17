"""Local retry review based on already issued requests. Never execute, edit or authorize a call."""

from __future__ import annotations

import re
from collections import Counter

from triage import (
    endpoint_dispatch,
    endpoint_groups,
    endpoint_progress,
    holmes_io,
    log_funnel,
    log_stages,
    query_arguments,
    query_review,
    table_columns,
    tool_coach,
    tool_review_card,
    turn_replay,
)

_LOG = "fetch_pod_logs"


def _candidate(item):
    advice, request, reply = item
    if advice.summary["code"] == "query_unquoted" and advice.params is None:
        # This advice suppresses duplicate previews. Recover the comparison
        # key only, never expose it or promote it back to a preview.
        problem = query_arguments.visible(request, reply)
        if problem is None:
            raise ValueError("unavailable comparison")
        return problem.params
    return advice.params


def _plain(req, reply):
    return query_arguments._unambiguous(req, reply) and all(
        e.get("data") in (None, "") and e.get("images") in (None, []) for e in (req, req["function"], reply)
    )


def _response(req, reply, name, params):
    if reply is None:
        return "pending"
    if not _plain(req, reply) or reply.get("name") != name:
        return "unverified"
    state, text = turn_replay.visible_body(params, reply, name)
    if state != "verified":
        return "unverified"
    if name == _LOG:
        status = reply.get("status")
        if status in (None, "success") and log_funnel.visible_totals(params, text):
            return "nonempty"
        if status in (None, "no_data") and log_stages.parse_page(params, text):
            return "empty"
        return "unverified"
    kind = query_review.TOOLS[name]
    data = query_review._object(text)
    checked = query_review.service_scope_params(params, data) if kind == "jq" else params
    category = query_review._classify(kind, checked, data)
    if category in ("empty", "nonempty"):
        return category
    return "diagnostic" if category in query_review.ERRORS else "unverified"


def _near(name, params, other):
    """Conservative collisions only. Never use a similar request's response as evidence."""
    if name == _LOG:
        fields = log_stages._FIELDS
        if not other.keys() <= fields:
            return "uncertain"
        full = dict.fromkeys(fields) | other
        pod = full["pod_name"]
        if (
            full["namespace"] == params["namespace"] == "boutique"
            and isinstance(pod, str)
            and re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,251}[a-z0-9]", pod)
            and pod != params["pod_name"]
        ):
            return None
        if not log_stages._scope(full):
            return "uncertain"
        return "near" if holmes_io._same_json(full, params) else None
    kind = query_review.TOOLS[name]
    full = dict.fromkeys(query_review._FIELDS[kind]) | other
    if not query_review._valid_query(kind, full):
        return "uncertain"
    if full["kind"].lower() != params["kind"].lower():
        return None
    if kind == "jq" and full["kind"].lower() == "endpointslices":
        return "near" if endpoint_dispatch._key(full) == endpoint_dispatch._key(params) else None
    for field in ("field_selector", "label_selector", "filter_pattern"):
        if field in full and not full[field] and not params.get(field):
            full[field] = params.get(field)
    full["kind"] = params["kind"]
    return "near" if holmes_io._same_json(params, full) else None


def _observe(source, candidate, requests, replies):
    name = source["function"]["name"]
    links = []
    for issued, (turn, req) in enumerate(requests, 1):
        fn = req["function"]
        if req is source or fn["name"] != name:
            continue
        actual = query_review._object(fn.get("arguments"))
        packet = replies.get(req["id"])
        if not _plain(req, {}):
            state = "uncertain"
        elif actual is None:
            # Only an unambiguous parser failure can rule out a different kind.
            problem = query_arguments.visible(req, packet) if packet and name in query_review.TOOLS else None
            if problem and problem.params["kind"].lower() != candidate["kind"].lower():
                continue
            state = "uncertain"
        elif holmes_io._same_json(actual, candidate):
            state = _response(req, packet, name, candidate)
        else:
            state = _near(name, candidate, actual)
        if state:
            links.append({"issued": issued, "turn": turn, "state": state})
    return links


def _route(flags, shared, filter_check):
    if "pending" in flags:
        return "wait"
    if flags.keys() & {"nonempty", "empty", "diagnostic", "unverified"}:
        return "inspect_reply"
    if shared:
        return "compare_previews"
    if flags:
        return "compare_requests"
    if filter_check:
        return "check_filter"
    return "review_preview"


def _field_pages(messages, items):
    """Join only current errors to earlier or simultaneous verified field observations."""
    if not any(a.summary["code"] in ("jq_index", "jq_iterate") for a, _, _ in items):
        return {}
    out = {}
    for group in endpoint_progress.at_decision(messages):
        for e in group["errors"]:
            if e["issued"] not in group["new_errors"]:
                continue
            key = tuple(e[k] for k in ("issued", "turn", "visible_from"))
            if key in out:
                raise ValueError("ambiguous field origin")
            out[key] = group["pages"]
    return out


def _alternatives(summary, pages, links, with_links):
    # The existing comparison owns identical, near and ambiguous requests.
    # Never use those as independent observations of an alternate projection.
    taken = {r["issued"] for r in links}
    key = tuple(summary[k] for k in ("issued", "turn", "visible_from"))
    keep = ("fields", "missing", "ready_label")
    if with_links:
        keep += ("issued", "turn", "visible_from")
    return [{k: p[k] for k in keep} for p in pages.get(key, ()) if p["issued"] not in taken]


def _comparison_params(advice, candidate):
    """Only compare verified slice previews. Keep issued keys for actual retry evidence."""
    if candidate and advice.summary["code"] in ("jq_index", "jq_iterate"):
        return {"label_selector": None, "field_selector": None, **candidate}
    return candidate


def _plan(messages, items, *, with_links=False):
    turns = (m for m in messages if m["role"] == "assistant")
    requests = [(i, req) for i, m in enumerate(turns, 1) for req in m.get("tool_calls") or ()]
    replies = {m["tool_call_id"]: m for m in messages if m["role"] == "tool"}
    candidates = [_candidate(item) for item in items]
    comparable = [_comparison_params(item[0], c) for item, c in zip(items, candidates, strict=True)]
    pages = _field_pages(messages, items)
    rows = []
    for (advice, req, _), candidate, key in zip(items, candidates, comparable, strict=True):
        view = tool_review_card._entry(advice.summary, req, shapes=True)
        if candidate is None:
            rows.append({**view, "route": "manual"})
            continue
        name = req["function"]["name"]
        shared = (
            sum(
                name == other[1]["function"]["name"] and holmes_io._same_json(key, params)
                for other, params in zip(items, comparable, strict=True)
            )
            > 1
        )
        links = _observe(req, candidate, requests, replies)
        flags = dict(sorted(Counter(r["state"] for r in links).items()))
        filter_check = advice.summary["code"] == "columns" and table_columns.needs_filter_check(candidate)
        route = _route(flags, shared, filter_check)
        alternatives = _alternatives(advice.summary, pages, links, with_links)
        if alternatives and route == "review_preview":
            route = "inspect_fields" if any(not p["missing"] for p in alternatives) else "check_missing"
        rows.append(
            {
                **view,
                **({"field_pages": alternatives} if alternatives else {}),
                "prior": flags,
                **({"links": links} if with_links else {}),
                "shared": shared,
                "text_filter": filter_check,
                "route": route,
            }
        )
    return {"version": 1, "issues": rows}


def plan(messages):
    """Inspect a prefix ending after a fresh reply. A response can never certify goal completion."""
    try:
        items = tool_review_card._items(messages)
        return _plan(messages, items) if items else None
    except tool_coach._INVALID:
        return None


def at_decision(messages):
    """Index safeguards for joining to confirmed hints. No saved archive order enters this computation."""
    items = tool_review_card._items(messages)
    if not items:
        return {}
    rows = _plan(messages, items, with_links=True)["issues"]
    keep = ("route", "prior", "links", "text_filter", "shared", "field_pages")
    by_key = {}
    for (a, _, _), row in zip(items, rows, strict=True):
        key = tuple(a.summary[k] for k in ("issued", "turn", "visible_from", "code"))
        if key in by_key or row["diagnostic"] != key[-1]:
            raise ValueError("inconsistent hint position")
        by_key[key] = {k: row[k] for k in keep if k in row}
    return by_key


_ACTIONS = {
    "manual": "人工核对原因和查询意图，当前没有可直接复核的修正稿。",
    "wait": "已有同参数请求尚未见回包，先等回复或检查执行状态。",
    "inspect_reply": "先核对同参数请求的已有回包，非空也不保证拿到所需字段。",
    "compare_previews": "同批有可能重复的修正稿，先核对能否共用。",
    "compare_requests": "已有请求近似或参数不明，先比较目标和范围。",
    "check_filter": "先按对象核对整行筛选，改列后匹配对象可能变化。",
    "check_log_filter": "先核对日志包含和排除条件，即使修好引号也可能没有结果。",
    "inspect_fields": "同范围的其他查询已在单页返回所需字段，先核对已有回包的对象、值和时效。",
    "check_missing": "同范围的其他查询只提供了部分字段，先核对每页还缺什么，不能跨页拼接。",
    "review_preview": "可核对修正稿和原查询意图。",
    "unknown": "未能核实当时的请求状态，保留原提示供人工核对。",
}
_NAMES = {
    "pending": "未见回包",
    "nonempty": "有数据",
    "empty": "空结果",
    "diagnostic": "工具诊断",
    "unverified": "回包未核实",
    "near": "参数近似",
    "uncertain": "参数未核实",
}


def describe(context):
    note = _ACTIONS[context["route"]]
    for item in context.get("links", ()):
        note += f"第 {item['turn']} 轮发出序号 {item['issued']}（{_NAMES[item['state']]}）。"
    for p in context.get("field_pages", ()):
        if "issued" in p:
            note += f"另有发出序号 {p['issued']}，第 {p['visible_from']} 轮可见。"
        note += "已见" + endpoint_groups._names(p["fields"])
        note += "，这页还缺" + endpoint_groups._names(p["missing"]) + "。" if p["missing"] else "，本页字段齐全。"
        if p["ready_label"]:
            note += "ready 别名不能证明已筛选就绪端点。"
    return note


def overview(contexts):
    labels = {
        "inspect_fields": "核对其他回包",
        "check_missing": "核对缺少字段",
        "review_preview": "核对修正稿",
        "check_filter": "核对整行筛选",
        "check_log_filter": "核对日志筛选",
        "wait": "等待回包",
        "inspect_reply": "检查已有回包",
        "compare_previews": "比较同批草稿",
        "compare_requests": "比较已发请求",
        "manual": "人工检查",
        "unknown": "状态未核实",
    }
    counts = Counter(item["route"] for item in contexts)
    return "、".join(f"{label} {counts[k]} 项" for k, label in labels.items() if counts[k])
