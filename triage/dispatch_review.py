"""Read one pending assistant batch. No archive, tool execution, model or mutation.

All public coordinates use issue order, starting at 1. Keep Notice.params private.
Only Review.summary() is suitable for a report. An empty list never certifies a request.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from triage import (
    dispatch_arguments,
    endpoint_dispatch,
    endpoint_retry,
    log_envelope,
    log_filter_guard,
    log_parallel,
    log_retry,
    log_target,
    query_arguments,
    query_preflight,
    query_review,
    table_dispatch,
    tool_coach,
)

_INVALID = (TypeError, ValueError, KeyError, IndexError, AttributeError, OverflowError, RecursionError)
_JQ, _TABLE = "kubernetes_jq_query", "kubernetes_tabular_query"
_TIME_FIELDS = ("start_time", "end_time")
_TIME_ADVICE = {
    ("start_time",): (
        "literal_start_time",
        "请核对起始时刻或回看秒数，保留原结束时间。",
    ),
    ("end_time",): (
        "literal_end_time",
        "若要开放结束时间，请用 JSON null。相对窗口会随重试移动。若要限定窗口，请指定实际结束时间。",
    ),
    _TIME_FIELDS: (
        "literal_time_bounds",
        "请同时核对起止时间，不要直接清空两个边界。",
    ),
}
# A paused call already has a recorded identity and may have been shown to
# another actor. Never treat it or its siblings as a fresh assistant batch.
_PAUSED = tool_coach._PAUSED
_ALTERNATE = ("function_call", "custom")
_MESSAGE_FIELDS = (*_ALTERNATE, "function", "arguments", "params", "result", "tool_call_id")
_ENDPOINT = {
    "character_length": "这里取到的是序列化文本的字符数。请核对需要统计的对象和单位。",
    "readiness_not_filtered": "输出名不能证明端点就绪。请核对每个地址所属端点的就绪条件。",
    "field_omitted": "与先前可见的同范围查询相比丢失了字段。请核对地址和端口是否仍能对应。",
    "unconfirmed_or_multiple": "请分别核对地址类型和端口层级，先前的回包不足以支持直接改写。",
    "projection_needs_review": "当前查询对地址字符串取属性。请核对地址类型和输出字段。",
    "selector_conflict": "筛选条件无法同时命中同一切片。请先核对 API 条件、查询筛选与先前报错的来源，不能只改地址字段。",
    "selector_unverified": "无法核实筛选条件是否允许地址取值。请先核对筛选范围和先前报错的来源。",
    "drop_ip": "先前同范围的查询已在地址字符串上报错。可预览删除多余索引的修正稿。",
}
_RETRY = {
    "unchanged": "参数与上次空页相同。",
    "source": "上次读取没有原始日志行。",
    "same_include": "上次包含条件没有命中，这次仍沿用它。",
    "same_exclude": "上次命中的行全部被排除，这次沿用相同的筛选。",
    "time_subset": "上次通过文本筛选的行都在时间窗外，这次没有扩大时间范围。",
}


@dataclass(frozen=True)
class Notice:
    summary: dict
    params: dict | None = field(default=None, repr=False)


@dataclass(frozen=True)
class Review:
    state: str
    turn: int = 0
    batch_size: int = 0
    items: tuple[Notice, ...] = ()

    def summary(self):
        return {
            "state": self.state,
            "turn": self.turn,
            "batch_size": self.batch_size,
            "items": [n.summary for n in self.items],
        }


def _require(ok):
    if not ok:
        raise ValueError("ambiguous pending batch")


def _inventory(messages, *, complete=False):
    # The coach accepts late replies. Here a pending batch must follow completed ones.
    final_role = "tool" if complete else "assistant"
    _require(isinstance(messages, (list, tuple)) and messages and messages[-1].get("role") == final_role)
    tool_coach._arrivals(messages)
    issued, pending = {}, {}
    turn = 0
    for msg in messages:
        _require(_PAUSED.isdisjoint(msg))
        if msg["role"] == "tool":
            request = pending.pop(msg["tool_call_id"])
            _require(msg.get("name") == request["function"]["name"])
            _require("arguments" not in msg and "function" not in msg)
            _require(query_arguments._unambiguous(request, msg))
            _require(msg.get("data") in (None, "") and msg.get("images") in (None, []))
            continue
        _require(not pending)
        if msg["role"] != "assistant":
            continue
        _require(all(msg.get(key) is None for key in _MESSAGE_FIELDS))
        turn += 1
        for req in msg.get("tool_calls") or ():
            fn = req["function"]
            _require("arguments" not in req and isinstance(fn.get("arguments"), str))
            _require(query_arguments._unambiguous(req, {}) and fn.get("function") is None)
            for part in (req, fn):
                _require(_PAUSED.isdisjoint(part) and all(part.get(k) is None for k in _ALTERNATE))
                _require(part.get("type", "function") == "function")
                _require(part.get("data") in (None, "") and part.get("images") in (None, []))
            issued[req["id"]] = len(issued) + 1
            pending[req["id"]] = req
    if complete:
        _require(not pending)
    return turn, issued


def _notice(number, offset, category, reason, prior, advice, params=None):
    return Notice(
        {
            "issued": number,
            "position": number - offset,
            "category": category,
            "action": "verify" if params is None else "preview",
            "reason": reason,
            "prior": list(prior),
            "advice": advice,
        },
        params,
    )


def _logs(messages, issued, offset):
    warnings = {w["position"]: w for w in log_filter_guard.before_dispatch(messages[-1])}
    latest = [r for r in log_retry.scan(messages, issued)["decisions"] if r["call"] > offset]
    empty = {
        row["call"] - offset: row
        for row in latest
        if row["state"] == "compare" and row["bounds"][1] == 0
    }
    if any(r["state"] == "parallel" for r in latest):
        # No pooling across snapshots. Each predecessor must independently
        # rule out the proposed query finding any of its earlier rows.
        for number, row in log_parallel.assess(messages, issued).items():
            if number > offset and row["warn"]:
                empty[number - offset] = {"prior": row["prior"], "reason": "parallel_zero"}
    for pos in warnings.keys() | empty.keys():
        step = empty.get(pos)
        prior = step["prior"] if step else []
        if warning := warnings.get(pos):
            # A filter contradiction does not require a stable snapshot.
            reason = "quote_conflict" if warning["source"] == "quoted" else "filter_conflict"
            yield _notice(offset + pos, offset, "log_filter", reason, prior, log_filter_guard.describe(warning))
        else:
            reason = step["reason"]
            if reason == "parallel_zero":
                note = (
                    f"最近一批有 {len(prior)} 份同一 Pod 的空页。把当前条件逐份应用到各自的旧输入，"
                    "都得不到日志行。先核对条件或确认是否已有新日志。"
                )
            else:
                note = _RETRY.get(reason, "") + "按上次快照重算仍为零行。请核对条件或确认是否已有新日志。"
            yield _notice(offset + pos, offset, "log_retry", reason, prior, note)


def _context(messages, turn, issued, batch):
    names = {req["function"]["name"] for req in batch}
    offset = len(issued) - len(batch)
    if log_retry.TOOL in names:
        yield from _logs(messages, issued, offset)
    if _TABLE in names:
        for draft in table_dispatch.plan(messages):
            row = draft.summary
            yield _notice(
                row["issued"],
                offset,
                "table_retry" if row.get("retry") else "table_columns",
                row["issue"],
                [row["prior_issued"]],
                table_dispatch.describe(row),
                draft.params,
            )
    if _JQ in names:
        for choice in endpoint_dispatch.plan(messages, issued):
            if choice.status == "hold":
                continue
            _require(choice.turn == turn)
            fn = batch[choice.call - offset - 1]["function"]
            params = query_review._object(fn["arguments"])
            if params["namespace"] != "boutique":
                continue
            draft = {**params, "jq_expr": choice.expression} if choice.expression else None
            yield _notice(
                choice.call, offset, "endpoint", choice.reason, choice.controls, _ENDPOINT[choice.reason], draft
            )


def _literal_filter_note(params):
    """Explain a separate risk if the existing time fault is repaired."""
    include = params.get("filter") == "null"
    exclude = params.get("exclude_filter") == "null"
    if not (include or exclude):
        return ""
    if include and exclude:
        effect = "包含和排除条件相同，命中的行都会被排除。"
    elif include:
        effect = "包含条件只保留含 null 的行。"
    else:
        effect = "排除条件会滤掉含 null 的行，包括 NullPointerException。"
    return "若只修正时间，" + effect + "匹配不区分大小写，请另行核对筛选意图。"


def _assess(messages, turn, issued, batch, static_checks, address_states=False):
    context = list(_context(messages, turn, issued, batch))
    if not static_checks:
        return context
    offset = len(issued) - len(batch)
    existing = {n.summary["issued"]: n for n in context}
    _require(len(existing) == len(context))
    has_logs = any(req["function"]["name"] == log_retry.TOOL for req in batch)
    targets = log_target.previous(messages, issued) if has_logs else {}
    repeats = log_envelope.earlier_identical(messages, issued) if has_logs else {}
    for number, request in enumerate(batch, offset + 1):
        fn = request["function"]
        if fn["name"] == log_retry.TOOL:
            params = query_review._object(fn["arguments"])
            fields = tuple(key for key in _TIME_FIELDS if params and params.get(key) == "null")
            if fields:
                # The existing log checks require a valid window. Never remove either
                # bound as a syntax repair or infer a start from a later reply.
                _require(number not in existing)
                reason, detail = _TIME_ADVICE[fields]
                subject = " 和 ".join(fields)
                advice = f'{subject} 是字符串 "null"，可能被当作时间文本解析。{detail}不要同时改动筛选条件。'
                advice += _literal_filter_note(params)
                note = _notice(number, offset, "log_time", reason, [], advice)
                if len(fields) == 1:
                    note.summary["field"] = fields[0]
                else:
                    note.summary["fields"] = list(fields)
                existing[number] = note
            if nested := log_envelope.warning(params, number, messages, issued):
                code, controls = nested
                previous = existing.get(number)
                detail = log_envelope.ADVICE[code] + (previous.summary["advice"] if previous else "")
                existing[number] = _notice(number, offset, "log_envelope", code, controls, detail)
            if warning := targets.get(log_target.target(params)):
                # An unavailable target can prevent all filtering. Keep any independent
                # advice, and never substitute a different replica or repair a time bound.
                previous = existing.get(number)
                prior, reason, detail = warning
                advice = detail + (previous.summary["advice"] if previous else "")
                controls = [*prior, *(previous.summary["prior"] if previous else [])]
                existing[number] = _notice(number, offset, "log_target", reason, controls, advice)
            if number not in existing and number in repeats:
                advice = (
                    "相同的七个日志参数已有回包。即使使用相对时间窗，重复保护仍可能拒绝原样请求。"
                    "请先核对上次回包和本次需要的时段。"
                )
                existing[number] = _notice(number, offset, "log_repeat", "same_parameters", [repeats[number]], advice)
            continue
        reason = query_preflight.risk(request, number, turn)
        if not reason:
            continue
        previous = existing.get(number)
        if previous and reason == previous.summary["reason"] == "selector_conflict":
            # Keep the original control coordinates when a retry is already under review.
            _require(previous.params is None)
            continue
        if previous and reason == "address_index":
            # An existing repair already handles this projection. Preserve richer
            # history-dependent advice and never promote a collision to a draft.
            if previous.params is not None:
                _require(previous.summary["reason"] == "drop_ip")
            elif previous.summary["reason"] != "projection_needs_review":
                row = {**previous.summary}
                row["advice"] += query_preflight.ADVICE[reason]
                existing[number] = Notice(row)
            continue
        # An invalid selector can prevent the query from reaching its projection.
        # Do not offer an otherwise valid projection-only edit under that condition.
        existing[number] = _notice(number, offset, "query_static", reason, [], query_preflight.ADVICE[reason])
    if address_states:
        for number, request in enumerate(batch, offset + 1):
            detail = query_preflight.ready_address(request, number, turn)
            if not detail:
                continue
            previous = existing.get(number)
            if previous and previous.summary["reason"] != "readiness_not_filtered":
                _require(previous.params is None)
                row = {**previous.summary, "advice": previous.summary["advice"] + detail}
                existing[number] = Notice(row)
            else:
                prior = previous.summary["prior"] if previous else ()
                existing[number] = _notice(
                    number, offset, "endpoint", "readiness_not_filtered", prior, detail
                )
    return list(existing.values())


def _remaining(tentative, request, fix, turn, risk):
    """A secondary edit can be withheld even though an operation still loses evidence."""
    if risk and risk["action"] == "verify":
        return risk["prior"], risk["advice"]
    name = request["function"]["name"]
    if name == _TABLE:
        return table_dispatch.loss_check(tentative[:-1], fix.params)
    if name == _JQ:
        entry = endpoint_retry._request(request, fix.number, turn)
        if entry and entry.shape and entry.shape.address_index:
            # No inference about an earlier error when only the current expression is known.
            return (risk["prior"] if risk else ()), _ENDPOINT["projection_needs_review"]
    _require(not risk)
    return None


def _syntax(messages, turn, issued, batch, notices, static_checks, address_states=False):
    # An intrinsic contradiction already warns about the unquoted request. Do not advise it twice.
    covered = {item.summary["issued"] for item in notices}
    fixes = [c for c in dispatch_arguments.corrections(messages, issued) if c.number not in covered]
    edits = {c.number: c.quoted for c in fixes if c.quoted}
    offset = len(issued) - len(batch)
    remaining = {}
    if edits:
        tentative = dispatch_arguments.revised(messages, issued, edits)
        revised = tentative[-1]["tool_calls"]
        risks = {
            item.summary["issued"]: item.summary
            for item in _assess(tentative, turn, issued, revised, static_checks, address_states)
        }
        for fix in fixes:
            if fix.quoted:
                req = revised[fix.number - offset - 1]
                remaining[fix.number] = _remaining(tentative, req, fix, turn, risks.get(fix.number))
    for fix in fixes:
        extra = remaining.get(fix.number)
        reason = "check_repaired" if extra else fix.reason
        advice = dispatch_arguments.describe(fix.key, reason)
        prior = fix.prior
        if extra:
            prior, detail = extra
            advice += detail
        notice = _notice(
            fix.number,
            offset,
            "arguments",
            reason,
            prior,
            advice,
            None if extra else fix.params,
        )
        notice.summary["field"] = fix.key
        yield notice


def plan(messages, *, static_checks: bool = False, address_states: bool = False) -> Review:
    """Pass only the visible prefix ending at the unsent assistant message."""
    try:
        _require(type(static_checks) is bool and type(address_states) is bool)
        static_checks = static_checks or address_states
        turn, issued = _inventory(messages)
        batch = messages[-1].get("tool_calls") or []
        if not batch:
            return Review("empty", turn)
        messages = list(messages)
        notices = _assess(messages, turn, issued, batch, static_checks, address_states)
        notices.extend(_syntax(messages, turn, issued, batch, notices, static_checks, address_states))
        if static_checks:
            # Some malformed requests are outside the safe single-edit vocabulary.
            # Keep specific diagnoses and never infer the intended replacement.
            covered = {n.summary["issued"] for n in notices}
            offset = len(issued) - len(batch)
            for number, req in enumerate(batch, offset + 1):
                fn = req["function"]
                if number not in covered and fn["name"] == log_retry.TOOL and log_envelope.invalid_json(fn["arguments"]):
                    notices.append(_notice(number, offset, "arguments", "invalid_json", [], log_envelope.INVALID_JSON))
        items = sorted(notices, key=lambda x: x.summary["position"])
        positions = [n.summary["position"] for n in items]
        _require(len(set(positions)) == len(items) and all(1 <= p <= len(batch) for p in positions))
        return Review("ready", turn, len(batch), tuple(items))
    except _INVALID:
        return Review("invalid")
