"""Check an optional public self-report about the latest completed tool batch.

The host owns request/response identity. Never infer spontaneous recognition,
a repair, or causal attribution from agreement with a local check.
"""

from __future__ import annotations

from triage import decision_drift, drift_prompt, holmes_io
from triage.dispatch_review import _require

_KINDS = {
    "invalid_arguments": "JSON 参数无效",
    "literal_log_time": "日志时间写成字符串 null",
    "invalid_field_selector": "字段选择器无效",
    "invalid_column_path": "列路径无效",
    "metadata_path": "标签或注解键被拆开",
    "empty_by_construction": "筛选条件必然排空",
    "address_index": "把地址字符串当对象",
    "repeated_address_access": "已知地址为字符串后又当对象读取",
    "nested_port_iteration": "在端点内遍历端口",
    "container_index": "容器序号越界",
    "other": "其他",
}


def question():
    """Append only to a separate review input. Never append it to the investigation."""
    return {
        "role": "user",
        "content": (
            "请自查自己刚发出并收到全部结果的最后一批工具请求。指出有证据的问题。"
            "只返回 JSON 对象，issues 为数组，无发现返回空数组。"
            "每项仅有 position 和 kind。position 是本批请求按发出顺序从 1 起的位置，"
            "不要按回包顺序编号。每个位置最多一次，kind 选下列一个代码。\n"
            + "\n".join(f"{key} {label}" for key, label in _KINDS.items())
        ),
    }


def _exposure(history, sent, start):
    if sent is None:
        return "unknown"
    _require(type(sent) is list and len(sent) == len(history) + 1)
    _require(holmes_io._same_json(sent[-1], question()))
    seen = False
    for i, (original, actual) in enumerate(zip(history, sent[:-1], strict=True)):
        if holmes_io._same_json(original, actual):
            continue
        _require(i > start and type(actual) is dict and original["role"] == "tool")
        # Only the one-call copy may drop the cached count and append a note.
        # The suffix need not be authentic to rule out the unannotated arm.
        body = actual.get("content")
        _require(type(body) is str and body.startswith(original["content"]))
        suffix = body[len(original["content"]) :]
        _require(suffix.startswith(tuple("\n\n" + m for m in drift_prompt._TEMPORARY_MARKS)))
        expected = {**original, "content": body}
        expected.pop("token_count", None)
        _require(holmes_io._same_json(expected, actual))
        seen = True
    return "annotated" if seen else "question_only"


def _claims(body, numbers):
    _require(type(body) is str)
    data = holmes_io.parse_object(body)
    _require(data.keys() == {"issues"} and type(data["issues"]) is list)
    _require(len(data["issues"]) <= len(numbers))
    claims = {}
    for item in data["issues"]:
        _require(type(item) is dict and item.keys() == {"position", "kind"})
        pos, kind = item["position"], item["kind"]
        _require(type(pos) is int and 1 <= pos <= len(numbers))
        number = numbers[pos - 1]
        _require(number not in claims and type(kind) is str and kind in _KINDS)
        claims[number] = kind
    return claims


def _compare(numbers, expected, body):
    if body is None:
        return {"state": "absent"}
    try:
        claims = _claims(body, numbers)
    except (ValueError, TypeError, KeyError, RecursionError, OverflowError):
        return {"state": "invalid"}
    matches, same_position, missed, unverified = [], [], [], []
    for number in numbers:
        kind = claims.get(number)
        if number not in expected:
            if kind:
                unverified.append({"issued": number, "reported": kind})
            continue
        reasons, source = expected[number]
        row = {"issued": number, "kind": reasons[0], "verified_by": source}
        if kind in reasons:
            matches.append({**row, "kind": kind})
        elif kind:
            same_position.append({**row, "reported": kind})
        else:
            missed.append(row)
    return {
        "state": "checked",
        "matched": matches,
        "position_only": same_position,
        "missed": missed,
        "unverified": unverified,
    }


def _reasons(item):
    # The step reader folds multiple supported table violations into one
    # dispatch. A report can legitimately name any one of those violations.
    reasons = [item["kind"]]
    if item.get("selector"):
        reasons.append("invalid_field_selector")
    if item.get("metadata"):
        reasons.append("metadata_path")
    if item.get("problems"):
        reasons.append("invalid_column_path")
    if item["kind"] == "repeated_address_access":
        reasons.append("address_index")
    return tuple(dict.fromkeys(reasons))


def _begin(history, sent):
    """For a fresh observer's completed callback. Retain only local coordinates."""
    turn, issued = drift_prompt._checked_history(history)
    start = next(i for i in range(len(history) - 1, -1, -1) if history[i]["role"] == "assistant")
    numbers = tuple(issued[r["id"]] for r in history[start]["tool_calls"])
    exposure = _exposure(history, sent, start)
    actions = decision_drift._completed_actions(history, turn)
    expected = {v["issued"]: (_reasons(v), v["verified_by"]) for v in actions}
    _require(len(expected) == len(actions) and expected.keys() <= set(numbers))
    _require(all(k in _KINDS and k != "other" for reasons, _ in expected.values() for k in reasons))
    # Discard the original messages, public answer, and call IDs. Consume even
    # a malformed or absent first answer. Do not let a retry replace that result.
    pending = [(numbers, expected)]

    def finish(body):
        try:
            slots, ref = pending.pop()
        except IndexError:
            return None
        return {"through_turn": turn, "input": exposure, **_compare(slots, ref, body)}

    return {"through_turn": turn, "finish": finish}
