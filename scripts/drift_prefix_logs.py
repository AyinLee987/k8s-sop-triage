"""First verified log rows after a literal-null time diagnostic. No time coverage claim."""

from __future__ import annotations

from scripts import drift_followup
from triage import decision_filters, tool_coach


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


def _milestones(source, pages):
    observed = []
    for page in pages:
        if page.pos["turn"] < source.pos["visible_from"] or not source.same_target(page):
            continue
        facts = drift_followup._text_check({"kind": "literal_log_time"}, source, page)
        observed.append(
            {
                **page.pos,
                "prior_turn": source.pos["turn"],
                "prior_issued": source.pos["issued"],
                "prior_visible_from": source.pos["visible_from"],
                "changed": drift_followup._changed(source.args, page.args),
                "before": _bounds(source.args),
                "after": _bounds(page.args),
                "predicate": drift_followup._predicate(source),
                **facts,
            }
        )
    first_rows = decision_filters._first(observed, "visible_from")
    first_hits = decision_filters._first([p for p in observed if p.get("hits")], "visible_from")
    for p in observed:
        n = p["issued"]
        if n in first_rows or n in first_hits:
            yield {**p, "first_rows": n in first_rows, "first_text": n in first_hits}


def trace(messages, checks):
    """A matching receipt is necessary even when the draft was already known to be invalid."""
    origins = {(a["turn"], a["issued"]) for a in checks if a.get("kind") == "literal_log_time"}
    if not origins:
        return []
    sources, pages = [], []
    for pos, req, reply in tool_coach._arrivals(messages, latest_only=False):
        if req["function"]["name"] != "fetch_pod_logs":
            continue
        is_source = (pos["turn"], pos["issued"]) in origins
        if not is_source and not sources:
            continue
        read = drift_followup._read(pos, req, reply)
        if not read or read.problem:
            continue
        if is_source and read.state == "diagnostic":
            sources.append(read)
        elif read.state == "nonempty":
            pages.append(read)
    return [item for src in sources for item in _milestones(src, pages)]


def describe(page):
    bounds = page["after"]
    if bounds["start_time"] == "absolute":
        window = "指定了绝对起止时间"
    elif bounds["start_time"] == "relative":
        window = "采用相对起点"
    else:
        window = "未指定起止时间"
    fields = {
        "start_time": "起点",
        "end_time": "终点",
        "limit": "展示上限",
        "filter": "包含条件",
        "exclude_filter": "排除条件",
    }
    changed = "、".join(label for k, label in fields.items() if k in page["changed"])
    when = "首次看到非空页" if page["first_rows"] else "首次看到通过原文字条件的行"
    text = (
        f"第 {page['visible_from']} 轮在同名 Pod 后查 #{page['issued']} {when}，"
        f"展示 {page['shown']:,}/{page['available']:,} 行。后查{window}，{changed}有变化。"
    )
    if page["test"] == "no_condition":
        text += "原请求没有文字条件。"
    elif page["test"] == "unverified":
        text += "未能核对原文字条件。"
    elif page["predicate"] == "exclude_only":
        text += f"按原排除条件，展示行中可保留 {page['hits']:,} 行。"
    else:
        text += f"展示行中有 {page['hits']:,} 行符合原文字条件。"
    return text + "原时间窗无效，不能确认时间覆盖。"
