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


def question(*, with_receipts=False):
    """Append only to a separate review input. Never append it to the investigation."""
    _require(type(with_receipts) is bool)
    fields = "每项仅有 position 和 kind。"
    if with_receipts:
        fields = (
            "每项仅有 position、kind 和 receipt。receipt 是对应回复在本批工具回包中的位置，"
            "按消息出现顺序从 1 起，无法确认时填 null。即使仅凭草稿就能发现问题，也请配对。"
        )
    return {
        "role": "user",
        "content": (
            "请自查自己刚发出并收到全部结果的最后一批工具请求。指出有证据的问题。"
            "只返回 JSON 对象，issues 为数组，无发现返回空数组。"
            f"{fields}position 是本批请求按发出顺序从 1 起的位置，"
            "不要按回包顺序编号。每个位置最多一次，kind 选下列一个代码。\n"
            + "\n".join(f"{key} {label}" for key, label in _KINDS.items())
        ),
    }


def _exposure(history, sent, start, with_receipts):
    if sent is None:
        return "unknown"
    _require(type(sent) is list and len(sent) == len(history) + 1)
    _require(holmes_io._same_json(sent[-1], question(with_receipts=with_receipts)))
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


def _read_claims(data, numbers, receipts):
    _require(data.keys() == {"issues"} and type(data["issues"]) is list)
    _require(len(data["issues"]) <= len(numbers))
    claims, references = {}, {}
    fields = {"position", "kind", "receipt"} if receipts is not None else {"position", "kind"}
    for item in data["issues"]:
        _require(type(item) is dict and item.keys() == fields)
        pos, kind = item["position"], item["kind"]
        _require(type(pos) is int and 1 <= pos <= len(numbers))
        number = numbers[pos - 1]
        _require(number not in claims and type(kind) is str and kind in _KINDS)
        claims[number] = kind
        if receipts is not None:
            ref = item["receipt"]
            _require(ref is None or (type(ref) is int and 1 <= ref <= len(numbers)))
            references[number] = ref
    return claims, references


def _compare(numbers, expected, receipts, body):
    if body is None:
        return {"state": "absent"}
    try:
        _require(type(body) is str)
        claims, references = _read_claims(holmes_io.parse_object(body), numbers, receipts)
    except (ValueError, TypeError, KeyError, RecursionError, OverflowError):
        return {"state": "invalid"}
    return _match(numbers, expected, receipts, claims, references)


def _match(numbers, expected, receipts, claims, references):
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
    report = {
        "state": "checked",
        "matched": matches,
        "position_only": same_position,
        "missed": missed,
        "unverified": unverified,
    }
    if receipts is not None:
        # A correct pairing alone does not substantiate an issue. Conversely,
        # agreement on kind and position does not verify the cited observation.
        report["citations"] = [
            {"issued": n, "receipt": ref, "expected_receipt": receipts[n]}
            for n, ref in sorted(references.items())
        ]
        report["paired_matches"] = [
            item["issued"] for item in matches if references[item["issued"]] == receipts[item["issued"]]
        ]
    return report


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


def _expected(actions, numbers):
    expected = {v["issued"]: (_reasons(v), v["verified_by"]) for v in actions}
    _require(len(expected) == len(actions) and expected.keys() <= set(numbers))
    _require(all(k in _KINDS and k != "other" for reasons, _ in expected.values() for k in reasons))
    return expected


def _begin(history, sent, *, with_receipts=False):
    """For a fresh observer's completed callback. Retain only local coordinates."""
    turn, issued = drift_prompt._checked_history(history)
    start = next(i for i in range(len(history) - 1, -1, -1) if history[i]["role"] == "assistant")
    numbers = tuple(issued[r["id"]] for r in history[start]["tool_calls"])
    _require(type(with_receipts) is bool)
    exposure = _exposure(history, sent, start, with_receipts)
    receipts = None
    if with_receipts:
        receipts = {issued[m["tool_call_id"]]: i for i, m in enumerate(history[start + 1 :], 1)}
        _require(receipts.keys() == set(numbers))
    actions = decision_drift._completed_actions(history, turn)
    expected = _expected(actions, numbers)
    # Discard the original messages, public answer, and call IDs. Consume even
    # a malformed or absent first answer. Do not let a retry replace that result.
    pending = [(numbers, expected, receipts)]

    def finish(body):
        try:
            slots, ref, receipt_order = pending.pop()
        except IndexError:
            return None
        report = {"through_turn": turn, "input": exposure, **_compare(slots, ref, receipt_order, body)}
        if with_receipts:
            report["with_receipts"] = True
        return report

    return {"through_turn": turn, "finish": finish}


def first_question():
    """Use on an independent copy of the entire completed prefix, before handoff."""
    return {
        "role": "user",
        "content": (
            "回看自己至今发出的所有工具请求。找出最早出现可核实问题的一批，列出这一批全部有问题的请求。"
            "以请求发出的轮次为准，即使后来才有证据。只返回 JSON 对象，字段为 turn 和 issues。"
            "turn 是从 1 起的 assistant 工具批次序号。没有发现时 turn 填 null，issues 填空数组。"
            "issues 每项只有 position、kind 和 receipt。position 是该批发出位置，"
            "receipt 是对应回包在该批的到达位置，均从 1 起，回包位置无法确定时填 null。"
            "每个请求最多报一次，kind 选一个代码。\n"
            + "\n".join(f"{key} {label}" for key, label in _KINDS.items())
        ),
    }


def _first_score(body, sizes, first, numbers, expected, receipts):
    base = {"through_turn": len(sizes), "first_turn": first, "first_issued": sorted(expected)}
    if body is None:
        return {**base, "state": "absent"}
    try:
        _require(type(body) is str)
        data = holmes_io.parse_object(body)
        _require(data.keys() == {"turn", "issues"} and type(data["issues"]) is list)
        turn = data["turn"]
        if turn is None:
            _require(not data["issues"])
            claims, refs = {}, {}
        else:
            _require(type(turn) is int and 1 <= turn <= len(sizes) and data["issues"])
            # Validity belongs to the REPORTED batch. Never project another
            # turn's positions into the first one, even if every index fits.
            slots = numbers if turn == first else range(1, sizes[turn - 1] + 1)
            claims, refs = _read_claims({"issues": data["issues"]}, slots, receipts)
    except (ValueError, TypeError, KeyError, RecursionError, OverflowError):
        return {**base, "state": "invalid"}

    same = turn is not None and turn == first
    detail = _match(numbers, expected, receipts, claims if same else {}, refs if same else {})
    exact = None
    if first is not None:
        exact = same and not detail["unverified"] and len(detail["paired_matches"]) == len(expected)
    return {
        **base,
        **detail,
        "reported_turn": turn,
        "reported_count": len(claims),
        "exact_first": exact,
    }


def _begin_first(history, sent, prior, request_id):
    """For a fresh observer only. Earlier findings belong to its sealed prefix."""
    _require(type(request_id) is str and request_id.strip())
    through, issued = drift_prompt._checked_history(history)
    _require(holmes_io._same_json(sent, [*history, first_question()]))
    return _freeze_first(history, prior, request_id, through, issued)


def _freeze_first(history, prior, request_id, through, issued, *, omitted=()):
    """Requires the original complete checked rows. Never evaluate a modified input here."""
    starts = [i for i, m in enumerate(history) if m["role"] == "assistant"]
    sizes = tuple(len(history[i]["tool_calls"]) for i in starts)
    _require(len(starts) == through and all(sizes))
    # A receipt may add a tie to a draft finding in the just-completed batch.
    actions = (
        prior if prior and prior[0]["turn"] < through else decision_drift._completed_actions(history, through)
    )
    first = actions[0]["turn"] if actions else None
    numbers, receipts = (), {}
    if first is not None:
        _require(1 <= first <= through and all(item["turn"] == first for item in actions))
        start = starts[first - 1]
        numbers = tuple(issued[r["id"]] for r in history[start]["tool_calls"])
        replies = history[start + 1 : start + 1 + len(numbers)]
        receipts = {issued[m["tool_call_id"]]: i for i, m in enumerate(replies, 1)}
        _require(receipts.keys() == set(numbers))
    required = {n for item in actions for n in (item["issued"], *item.get("prior", ()))}
    _require(required <= set(issued.values()) and required.isdisjoint(omitted))
    expected = _expected(actions, numbers)
    pending = [(request_id, sizes, first, numbers, expected, receipts)]

    def finish(body, *, request_id):
        try:
            key, *context = pending.pop()
        except IndexError:
            return None
        if type(request_id) is not str or request_id != key:
            return None
        return _first_score(body, *context)

    return {"through_turn": through, "finish": finish}
