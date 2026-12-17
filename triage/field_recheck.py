"""Keep a later equivalent read distinct from the original field correction.

Only the current prefix and the original issue number are available. Never
claim that a backend ran, or that refusal wording proves a duplicate block.
"""

from __future__ import annotations

from triage import (
    dispatch_review,
    field_evidence,
    log_retry,
    query_arguments,
    query_review,
    tool_coach,
    tool_evidence,
    turn_replay,
)

_PENDING = "本轮请求与先前修正的查询等价，可能触发去重。请单独核对本轮回包。"
_UNKNOWN = "后续复查没有可核实的新查询结果。先前字段只反映当时的观察，不能据此确认当前状态。"
_SEPARATE = "复查有单独的查询回包。请按本轮对象和字段核对，不能沿用先前的字段结论。"
_MULTIPLE = "同一批次有多次等价复查。返回先后不能确定取值先后，需要逐条核对。"


def _observation(row, reply, name, original, kind):
    sent = query_review._object(row["function"]["arguments"])
    if not query_arguments._plain(row, reply) or not query_arguments._unambiguous(row, reply):
        return {"state": "unverified"}
    issue, text = tool_evidence.unpack(reply.get("content"), sent, row["id"], name, require_echo=True)
    if issue:
        return {"state": "unverified"}
    if text == log_retry.REPEAT_TEXT + ":\n\n":
        return {"state": "repeat_text"}
    flag, body = turn_replay.visible_body(sent, reply, name)
    if flag != "verified":
        return {"state": "unverified"}
    # Only after validating the actual echo, use the equivalent original
    # full query to check the visible reply's scope and projected layout.
    data = query_review._object(body)
    result = query_review._classify(query_review.TOOLS[name], original, data)
    if result == "nonempty" and kind is not None:
        return {"state": result, "evidence": field_evidence._coverage(kind, row, original, data)}
    if result in ("empty", "nonempty"):
        return {"state": result}
    return {"state": "unverified" if result == "unknown" else "diagnostic"}


def _note(source, pending, last):
    if not pending and not last:
        return None
    advice = []
    if last:
        if len(last) > 1:
            advice.append(_MULTIPLE)
        good = sum(item["state"] in ("empty", "nonempty") for item in last)
        if 0 < good < len(last):
            advice.append("部分复查没有可核实的新查询结果，请按调用编号区分回包，不能用旧值补齐。")
        elif not good:
            advice.append(_UNKNOWN)
        else:
            advice.append(_SEPARATE)
    if pending:
        advice.append(_PENDING)
    return {"source": source, "pending": pending, "last": last, "advice": advice}


def review(messages, *, source, kind=None):
    """Latest matching batch plus pending attempts at an unsigned decision.

    source is the one-based issue number of the already selected query.
    If kind is given, measure that projection separately for every nonempty reply.
    Only allow optional null omissions supported by its tool serializer.
    """
    try:
        if type(source) is not int or source < 1:
            return None
        _, issued = dispatch_review._inventory(messages)
        arrivals = tool_coach._arrivals(messages[:-1], latest_only=False)
        ((pos, original, _),) = [entry for entry in arrivals if entry[0]["issued"] == source]
        fn = original["function"]
        name = fn["name"]
        params = query_review._object(fn["arguments"])
        if not query_review._valid_query(query_review.TOOLS[name], params) or params["namespace"] != "boutique":
            return None

        def same(row):
            other = row["function"]
            return name == other["name"] and tool_evidence.parameters_match(
                name, params, query_review._object(other["arguments"])
            )

        pending = [issued[r["id"]] for r in messages[-1].get("tool_calls") or () if same(r)]
        last = []
        for item, row, reply in reversed(arrivals):
            if item["turn"] <= pos["turn"] or (last and item["turn"] != last[0]["turn"]):
                break
            if same(row):
                last.append(
                    {
                        "turn": item["turn"],
                        "issued": item["issued"],
                        **_observation(row, reply, name, params, kind),
                    }
                )
        return _note(source, pending, list(reversed(last)))
    except dispatch_review._INVALID:
        return None
