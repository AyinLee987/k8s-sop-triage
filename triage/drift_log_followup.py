"""Bind later displayed log lines to earlier literal time errors, without inferring time coverage."""

from __future__ import annotations

from triage import (
    decision_filters,
    decision_log_time,
    decision_recovery,
    holmes_io,
    log_funnel,
    log_preview,
    log_retry_bounds,
    log_selection,
    log_stages,
    log_time,
    query_review,
    tool_coach,
    tool_retry_context,
    turn_replay,
)

_LOG = "fetch_pod_logs"


def _bounds(args):
    def classify(key):
        if key not in args:
            return "omitted"
        value = args[key]
        if value is None:
            return "unset"
        if not value:
            return "blank"
        if value == "null":
            return "literal_null"
        return "relative" if value.startswith("-") else "absolute"

    return {k: classify(k) for k in ("start_time", "end_time")}


def _changed(before, after):
    return sorted(
        k
        for k in before.keys() | after.keys()
        if k not in before or k not in after or not holmes_io._same_json(before[k], after[k])
    )


def _rule(params, *, quoted=False):
    if any(
        text and not log_retry_bounds._literals(text, quoted=quoted)
        for text in (params["filter"], params["exclude_filter"])
    ):
        return None
    include, exclude = (decision_recovery._literal(params[k]) for k in ("filter", "exclude_filter"))

    def keeps(line):
        return (not include or include.search(line) is not None) and (
            not exclude or exclude.search(line) is None
        )

    return keeps


def displayed(params, body, totals, *, quoted=False):
    """Check the new page against its own filters BEFORE considering any earlier ones."""
    rule = _rule(params, quoted=quoted)
    if rule is None:
        return None
    text, footer = log_preview.split_output(body.replace("\r\n", "\n").lstrip("\n"))
    lines = text.splitlines()
    if not footer or len(lines) != totals["shown"] or not lines:
        return None
    checked = []
    for line in lines:
        content = log_selection._content(line, totals["multiple_containers"], params["pod_name"])
        if not content or not content.strip() or not rule(content):
            return None
        checked.append(content)
    return checked


def _page(sent, request, reply):
    if not tool_retry_context._plain(request, reply) or reply.get("status", "success") != "success":
        return None
    params = log_stages.log_parameters(sent)
    if not log_stages._request_service(params):
        return None
    # New omission cases require the full serialized echo. Preserve the
    # established exclusion-only convention. Keep sent for the change list.
    legacy = params.keys() - sent.keys() <= {"exclude_filter"} and not log_stages.extended_display_window(
        params
    )
    expected = sent if legacy else params
    state, body = turn_replay.visible_body(expected, reply, _LOG)
    if state != "verified" or reply.get("name") != _LOG:
        return None
    if not log_stages.followup_service(params) and not (
        params["end_time"] is None and log_time.timestamp_ns(params["start_time"]) is not None
    ):
        return None
    totals = log_funnel._formatted_totals(params, body, followup=True)
    if not totals or not (lines := displayed(params, body, totals)):
        return None
    return totals, lines


def _evidence(original, lines):
    if not original["filter"] and not original["exclude_filter"]:
        return {"predicate": "none", "test": "no_condition"}
    predicate = "include" if original["filter"] else "exclude_only"
    if original["filter"] == "null":
        predicate = "literal_null"
    if not (rule := _rule(original)):
        return {"predicate": predicate, "test": "unverified"}
    return {"predicate": predicate, "test": "as_written", "hits": sum(map(rule, lines))}


def _milestones(source, sent, pages):
    observed = []
    for pos, args, available, lines in pages:
        if pos["turn"] < source["visible_from"]:
            continue
        observed.append(
            {
                **pos,
                "prior_turn": source["turn"],
                "prior_issued": source["issued"],
                "prior_visible_from": source["visible_from"],
                "changed": _changed(sent, args),
                "before": _bounds(sent),
                "after": _bounds(args),
                "shown": len(lines),
                "available": available,
                **_evidence(decision_log_time._expanded(sent), lines),
            }
        )
    first_rows = decision_filters._first(observed, "visible_from")
    first_hits = decision_filters._first([p for p in observed if p.get("hits")], "visible_from")
    for p in observed:
        n = p["issued"]
        if n in first_rows or n in first_hits:
            yield {**p, "first_rows": n in first_rows, "first_text": n in first_hits}


def latest(history, first, turn):
    """Return only new rows or first hits, selected over the complete visible prefix."""
    sources = [a for a in first if a["kind"] == "literal_log_time" and a["turn"] < turn]
    if not sources or not any(req["function"]["name"] == _LOG for _, req, _ in tool_coach._arrivals(history)):
        return []
    return [p for p in trace(history, sources) if p["visible_from"] == turn + 1 and p["turn"] == turn]


def _comparison(p):
    if p["test"] == "no_condition":
        return "原请求未设文字筛选。"
    if p["test"] == "unverified":
        return "原文字条件未核实。"
    if p["predicate"] == "exclude_only":
        return f"按原排除条件可保留 {p['hits']:,} 行。"
    return f"展示行中 {p['hits']:,} 行符合原文字条件。"


def notes(pages):
    """Group tied origins on the observed page without repeating its counters."""
    grouped = {}
    for p in pages:
        grouped.setdefault(p["issued"], []).append(p)
    result = {}
    for n, rows in grouped.items():
        first = rows[0]
        text = f"同名 Pod 后查 #{n} 展示 {first['shown']:,}/{first['available']:,} 行。"
        for p in sorted(rows, key=lambda v: v["prior_issued"]):
            text += f"第 {p['prior_turn']} 轮 #{p['prior_issued']} 时间参数报错。" + _comparison(p)
        result[n] = text + "原时间窗无效，无法确认时间覆盖。"
    return result


def trace(messages, checks):
    """The first actual error receipt, not the draft alone, enables comparisons."""
    origins = {(a["turn"], a["issued"]) for a in checks if a.get("kind") == "literal_log_time"}
    if not origins:
        return []
    sources = []
    pages = {}
    for pos, req, reply in tool_coach._arrivals(messages, latest_only=False):
        fn = req["function"]
        if fn["name"] != _LOG or not (sent := query_review._object(fn["arguments"])):
            continue
        namespace, pod = sent.get("namespace"), sent.get("pod_name")
        if not isinstance(namespace, str) or not isinstance(pod, str):
            continue
        key = (namespace, pod)
        if (pos["turn"], pos["issued"]) in origins:
            if decision_log_time._fields(req) and decision_log_time._matches(req, reply):
                sources.append((pos, sent, key))
                pages.setdefault(key, [])
        elif key in pages and (valid := _page(sent, req, reply)):
            totals, lines = valid
            pages[key].append((pos, sent, totals["available"], lines))
    return [item for pos, args, key in sources for item in _milestones(pos, args, pages[key])]
