"""Link two comparable /cart log filters without assuming they saw the same records."""

from __future__ import annotations

from collections import defaultdict

from triage import (
    drift_prompt,
    log_funnel,
    log_pages,
    log_preview,
    log_stages,
    query_review,
    route_counts,
    tool_coach,
    tool_retry_context,
    turn_replay,
)
from triage.dispatch_review import _require

_TOOL = "fetch_pod_logs"
_CART = {"GET /cart": "path", "POST /cart": "post"}
_PATTERNS = {route_counts.ROUTES[label] + suffix for label in _CART for suffix in ("", route_counts.THREE)}


def _page(req, reply, params, label, three, *, for_table):
    if reply.get("name") != _TOOL or not tool_retry_context._plain(req, reply):
        return None
    status, text = turn_replay.visible_body(params, reply, _TOOL)
    if status != "verified":
        return None
    counts = log_funnel._formatted_totals(params, text, stages=True)
    if not counts:
        # Allow three-digit misses for the report comparison as well as POST misses.
        allow_empty = three if for_table else label == "POST /cart"
        if not allow_empty or reply.get("status", "no_data") != "no_data":
            return None
        empty = log_stages.parse_page(params, text)
        if (
            not empty
            or empty["multiple_containers"]
            or empty["stage"] != "include"
            or not log_pages._time_bounds(params, text, True)
        ):
            return None
        return {"total": empty["total"], "matched": 0, "available": 0, "shown": 0}, None
    if reply.get("status", "success") != "success" or counts["multiple_containers"] or counts["shown"] != 1:
        return None
    body, footer = log_preview.split_output(text.replace("\r\n", "\n").lstrip("\n"))
    # The path-only predicate can return either verb. Never label the entire page by its witness.
    sample = route_counts._sample(body, params, footer, label, three)
    same_method = bool(sample)
    if label == "GET /cart" and not sample:
        sample = route_counts._sample(body, params, footer, "POST /cart", three)
    if not sample:
        return None
    return {key: counts[key] for key in ("total", "matched", "available", "shown")}, (
        sample[0],
        body,
        same_method,
    )


def _describe(path, post, three):
    def count(p):
        return f"#{p['issued']} 文本命中 {p['matched']} 行，时间筛选后 {p['available']} 行"

    note = f"{count(path)}。{count(post)}。前者按路径，后者另限 POST。"
    note += "仅凭回包无法确认同一批记录。须核实窗内记录相同、筛选准确、每笔一行且只有 GET 和 POST，"
    if three:
        return (
            note + "才能相减得三位数耗时的 GET 数。三位数含低于 180 毫秒的值，也漏掉 1000 毫秒及以上。"
            "慢请求请在同一份记录中按方法和实际耗时统计。"
        )
    return note + "才能相减得 GET 数。缺证时请在路径查询的原始输入中直接统计 GET。"


def possible(history):
    """Cheap suppression only. Positive results still need the entire original prefix."""
    try:
        draft = next(m for m in reversed(history) if m["role"] == "assistant")
        for request in draft.get("tool_calls") or ():
            fn = request["function"]
            if fn["name"] == _TOOL:
                params = query_review._object(fn["arguments"])
                if params and isinstance(params.get("filter"), str) and params["filter"] in _PATTERNS:
                    return True
    except Exception:  # noqa: BLE001 - this optional scan never authorizes a note
        return False
    return False


def _observations(history, *, for_table):
    """Check all visible route pages. An unreadable request peer can veto a pair."""
    observations = []
    seen, conflicts = {}, set()
    for pos, req, reply in tool_coach._arrivals(history, latest_only=False):
        fn = req["function"]
        if fn["name"] != _TOOL:
            continue
        raw = query_review._object(fn["arguments"])
        if not raw:
            continue
        # Omitted null can match the stored echo. It can veto an ambiguous pair, not establish one.
        params = {"exclude_filter": None, **raw}
        if log_stages._scope(params) != "frontend" or not (scope := route_counts._key(params)):
            continue
        # Evidence for a repeated request ID may already conflict on another visible page.
        # Do not look ahead at a later batch or reject unrelated pairs on a different Pod.
        label, three = route_counts._FILTERS[params["filter"]]
        page = (
            _page(req, reply, params, label, three, for_table=for_table) if "exclude_filter" in raw else None
        )
        key = None
        if page and page[1]:
            identity, body, same_method = page[1]
            key = (params["pod_name"], identity)
            if seen.setdefault(key, body) != body:
                conflicts.add(key)
            if for_table and not same_method:
                page = None
        observations.append((scope, label, three, pos, page, key))
    for scope, label, three, pos, page, key in observations:
        counts = {**pos, **page[0]} if page and key not in conflicts else None
        yield scope, label, three, pos, counts


def review(history):
    """Only pairs first completed by the latest batch. No inference about the cause of an incident."""
    turn, _ = drift_prompt._checked_history(history)
    start = next(i for i, m in enumerate(history) if m["role"] == "assistant")
    _require(all(m["role"] in ("assistant", "tool") for m in history[start:]))
    groups = defaultdict(lambda: {"path": [], "post": []})
    for scope, label, three, pos, counts in _observations(history, for_table=False):
        if side := _CART.get(label):
            groups[scope, three][side].append((pos, counts))
    pairs = []
    for (_, three), group in groups.items():
        if any(len(rows) != 1 for rows in group.values()):
            continue
        if max(rows[0][0]["turn"] for rows in group.values()) != turn:
            continue
        pair = {}
        for side, rows in group.items():
            _, counts = rows[0]
            if not counts:
                break
            pair[side] = counts
        else:
            pairs.append(
                {**pair, "three_digits": three, "note": _describe(pair["path"], pair["post"], three)}
            )
    pairs.sort(key=lambda p: (p["path"]["issued"], p["post"]["issued"]))
    return {"through_turn": turn, "pairs": pairs}
