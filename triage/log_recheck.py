"""Review an equivalent log read after a host adopts a fixed-window quote repair.

Only public message prefixes are accepted. No log text, query, tool id, historical
receipt or saved decision leaves this module. A warning is never a request to retry.
"""

from __future__ import annotations

from triage import (
    dispatch_review,
    field_recheck,
    log_arguments,
    log_funnel,
    log_pages,
    log_preview,
    log_retry,
    log_stages,
    query_review,
    tool_coach,
    tool_evidence,
    turn_replay,
)

_TOOL = log_retry.TOOL
_UNKNOWN = {"state": "unverified"}


def _observation(row, reply, params):
    sent = query_review._object(row["function"]["arguments"])
    # Echo validation must use this actual request. Only the subsequent page
    # parsing can rely on the equivalent explicit null in the original query.
    issue, text = tool_evidence.unpack(reply.get("content"), sent, row["id"], _TOOL, require_echo=True)
    if issue:
        return _UNKNOWN.copy()
    if text == log_retry.REPEAT_TEXT + ":\n\n":
        return {"state": "repeat_text"}
    status, body = turn_replay.visible_body(sent, reply, _TOOL)
    if status != "verified":
        return _UNKNOWN.copy()
    footer = log_preview.split_output(body.replace("\r\n", "\n").lstrip("\n"))[1]
    if not footer or not log_pages._time_bounds(params, footer, require_closed=True):
        return _UNKNOWN.copy()
    if reply.get("status", "no_data") == "no_data" and (page := log_stages.parse_page(params, body)):
        return {"state": "empty", "shown": 0, "multiple_containers": page["multiple_containers"]}
    if reply.get("status", "success") == "success" and (counts := log_funnel.visible_totals(params, body)):
        return {
            "state": "nonempty",
            "shown": counts["shown"],
            "multiple_containers": counts["multiple_containers"],
        }
    return _UNKNOWN.copy()


def _note(source, pending, last):
    if not pending and not last:
        return None
    advice = []
    if len(last) > 1:
        advice.append("同批有多次日志复查，请按发出编号分别核实。回包顺序不能确定取值先后。")
    if any(item["state"] in ("empty", "nonempty") for item in last):
        advice.append("本轮有独立日志页。展示行数不能证明覆盖了所有时间和容器。")
    if any(item["state"] in ("repeat_text", "unverified") for item in last):
        advice.append("部分或全部复查缺少可核实的新日志页。不能沿用先前结果或仅凭提示判断后端是否执行。")
    if pending:
        advice.append("待发日志请求与先前修正的请求等价，可能触发去重。请单独核对本次回包。")
    return {"source": source, "pending": pending, "last": last, "advice": advice}


def review(messages, *, source):
    """Use the host's one-based issue number, never infer that a repair was adopted."""
    try:
        if type(source) is not int or source < 1:
            return None
        _, issued = dispatch_review._inventory(messages)
        arrivals = tool_coach._arrivals(messages[:-1], latest_only=False)
        ((pos, original, _),) = [entry for entry in arrivals if entry[0]["issued"] == source]
        fn = original["function"]
        params = query_review._object(fn["arguments"])
        if fn["name"] != _TOOL or not log_arguments._scope(params):
            return None

        def same(row):
            other = row["function"]
            # The log serializer can fill an omitted exclude_filter with null.
            return other["name"] == _TOOL and tool_evidence.parameters_match(
                _TOOL, query_review._object(other["arguments"]), params
            )

        def observe(row, reply):
            return _observation(row, reply, params)

        return _note(source, *field_recheck._later(messages, issued, arrivals, pos, same, observe))
    except dispatch_review._INVALID:
        return None
