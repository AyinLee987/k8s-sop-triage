"""Opt-in, single-completion evidence notes. Never persist modified tool messages."""

from __future__ import annotations

from copy import deepcopy

from triage import (
    decision_columns,
    decision_drift,
    decision_filters,
    decision_status,
    dispatch_review,
    holmes_io,
    incident_scope,
)

_MARK = "【本次日志核对】"
_VERIFIED = "【本地动作核对】"
_SCOPE = "【单笔失败与慢请求】"
_CART = "【购物车计数口径】"
_GUIDANCE = "【改稿前核对】"
_ASSERTION = "【可选日志核对】"
_REVISION = "【发布序号补查】"
_COUNT_GUIDE = "【日志计数说明】"
_COUNT_TEXT = "本版 fetch_pod_logs 的 Matched 统计文本包含条件的命中数，Display 里 of 后的数字统计工具按时间筛选后、执行 limit 前的行数。"
_DISPLAY_TEXT = "Matched 是时间筛选前的文本命中数。Showing all 表示时间筛选后留下的行都已展示，差额不是 limit 截断。仍需核对实际查询边界是否覆盖观察段。"
_WINDOW_GUIDE = "【日志执行时段】"
_READER_GUIDE = "【日志读取】"
_CART_FOLLOWUP = "【加购日志补查】"
_TEMPORARY_MARKS = (
    _COUNT_GUIDE, _MARK, _VERIFIED, _SCOPE, _CART, _GUIDANCE, _ASSERTION, _REVISION,
    _WINDOW_GUIDE, _READER_GUIDE, _CART_FOLLOWUP,
)
_REPLY_FIELDS = {"role", "name", "tool_call_id", "content", "token_count", "status", "error", "return_code"}


def _origin(page):
    matched = page["matched"]
    fact = (
        f"文本筛选先命中 {matched} 行，又排除了全部 {matched} 行。"
        if matched
        else "包含条件本次命中 0 行，没有实际删掉匹配行。"
    )
    return (
        f"第 {page['turn']} 轮发出 #{page['issued']} 的排除条件覆盖了全部包含条件。"
        + fact
        + "仅改时间窗仍会返回空页。请核对两项筛选的目的，不能据此排除异常。"
    )


def _status(page):
    hidden = page["available"] - page["shown"]
    tail = f"另有 {hidden} 行未展示，内容未知。" if hidden else ""
    return (
        f"若目标是查 HTTP 500，第 {page['turn']} 轮发出 #{page['issued']} 展示的 {page['shown']} 行中，"
        "数字 500 只出现在时间戳、请求编号或耗时中。" + tail + "请核对请求完成行的状态字段。"
    )


def _verified_text(item, *, earlier=False):
    """Use local coordinates, fixed descriptions and recognized fields only."""
    kind = item["kind"]
    source = {"draft": "草稿", "reply": "该请求的回包" if earlier else "本次回包"}[item["verified_by"]]
    label = f"第 {item['turn']} 轮发出 #{item['issued']}，依据{source}核实。"
    if kind == "invalid_arguments":
        detail = f"参数第 {item['line']} 行第 {item['column']} 列无法按 JSON 解析。"
        if "field" in item:
            problem = {"unquoted": "缺少双引号", "missing_value": "缺少值"}[item["problem"]]
            detail += f"请核对 {item['field']} 是否{problem}。"
    elif kind == "literal_log_time":
        detail = "、".join(item["fields"]) + ' 写成了字符串 "null"，无法解析为时间。请核对原时间范围。'
    elif kind in ("invalid_field_selector", "invalid_column_path", "metadata_path"):
        detail = "field_selector 缺少比较运算符。" if "selector" in item else ""
        for p in item.get("problems", ()):
            detail += f"第 {p['column']} 列的字段路径无法解析。"
        for p in item.get("metadata", ()):
            field = {"labels": "标签", "annotations": "注解"}[p["map"]]
            detail += f"第 {p['column']} 列把{field}键拆成了多层路径，无法取得完整键的值。"
        if item.get("metadata"):
            detail += "空列不能证明键不存在。请保留对象名和筛选范围。"
    elif kind in ("empty_by_construction", "repeated_address_access"):
        detail = "".join(decision_drift.REASONS[kind])
    elif kind == "container_index":
        detail = decision_columns.describe_container(item["column"], item.get("field", "image"))
    elif kind == "address_index":
        detail = "对地址字符串读取了 .ip。地址元素本身就是字符串。"
    elif kind == "nested_port_iteration":
        detail = "在端点内遍历了空的端口字段。请核对所属切片的端口。"
    else:
        raise ValueError("unsupported tool finding")
    dispatch_review._require(detail)
    return label + detail


def _log_notes(history, turn):
    # Do not accept a caller's diagnosis, a previous display, or the next model choice.
    notes = {}
    for row in decision_filters.latest(history, turn + 1):
        if row["state"] == "origin" and row["turn"] == turn:
            notes[row["issued"]] = _origin(row)
    for page in decision_status.collect(history):
        if page["turn"] == turn:
            dispatch_review._require(page["issued"] not in notes)
            notes[page["issued"]] = _status(page)
    return notes


def _changes(history, turn, issued, verified):
    address_errors = set()
    if verified:
        mark = _VERIFIED
        actions = decision_drift._completed_actions(history, turn)
        notes = {v["issued"]: _verified_text(v) for v in actions}
        address_errors = {
            v["issued"] for v in actions if v["kind"] in ("address_index", "repeated_address_access")
        }
    else:
        mark = _MARK
        notes = _log_notes(history, turn)
    return _suffixes(history, issued, mark, notes), address_errors


def _suffixes(history, issued, mark, notes):
    if not notes:
        return {}
    edits = {}
    for index in range(len(history) - 1, -1, -1):
        msg = history[index]
        if msg["role"] != "tool":
            break
        number = issued[msg["tool_call_id"]]
        if number in notes:
            dispatch_review._require(msg.keys() <= _REPLY_FIELDS and type(msg.get("content")) is str)
            edits[index] = "\n\n" + mark + notes.pop(number)
    dispatch_review._require(not notes)
    return edits


def _clean(history):
    return holmes_io._same_json(history, history) and all(
        ("token_count" not in m or holmes_io.valid_counter(m["token_count"]))
        and m.get("content") != decision_drift._BATCH_BOUNDARY
        and not (m.get("role") == "tool" and m.get("content") == decision_drift._OMITTED_LOG)
        and all(mark not in str(m.get("content", "")) for mark in _TEMPORARY_MARKS)
        for m in history
    )


def _tool_note(item, *, earlier=False):
    return {
        "issued": item["issued"],
        "kind": item["kind"],
        "verified_by": item["verified_by"],
        "note": _verified_text(item, earlier=earlier),
    }


def _plain_replies(history):
    return all(
        m["role"] != "tool" or (m.keys() <= _REPLY_FIELDS and type(m.get("content")) is str) for m in history
    )


def _checked_history(history):
    dispatch_review._require(type(history) is list)
    turn, issued = dispatch_review._inventory(history, complete=True)
    dispatch_review._require(_clean(history))
    dispatch_review._require(_plain_replies(history))
    return turn, issued


def _first_prior(history, turn):
    # The caller may never have submitted an earlier prefix. Reconstruct it
    # from this request only. The full history has already passed _inventory.
    prior = 0
    for i, message in enumerate(history):
        if message["role"] != "assistant":
            continue
        if prior:
            items = decision_drift._completed_actions(history[:i], prior)
            if items:
                return items
        prior += 1
    dispatch_review._require(prior == turn)
    return []


def _first_completed(history, turn, current):
    if items := _first_prior(history, turn):
        return [{"turn": item["turn"], **_tool_note(item, earlier=True)} for item in items]
    return [{"turn": turn, **item} for item in current]


def verified_batch(history, *, compacted, with_first=False):
    """Standalone completed-prefix check. Return no user text or message copies.

    The caller must supply original uncompressed messages. This does not prove
    that a subsequent choice exists, nor that a provider received a note.
    """
    dispatch_review._require(compacted is False and type(with_first) is bool)
    turn, _ = _checked_history(history)
    end = next(i for i in range(len(history) - 1, -1, -1) if history[i]["role"] == "assistant")
    items = decision_drift._completed_actions(history, turn)
    result = {
        "turn": turn,
        "replies": len(history) - end - 1,
        "actions": [_tool_note(v) for v in items],
    }
    if with_first:
        result["first_verified"] = _first_completed(history, turn, result["actions"])
    return result


def _answer_note(v):
    """Only reader-generated coordinates and the arithmetic, never a replacement answer."""
    dispatch_review._require(v["kind"] == "median_conflict" and v["issued"] is None)
    return {
        **{
            k: v[k]
            for k in (
                "issued",
                "kind",
                "verified_by",
                "field",
                "basis",
                "count",
                "rank",
                "reported_ms",
                "median_ms",
            )
        },
        "note": (
            f"第 {v['turn']} 轮 {v['field']} 写了 {v['reported_ms']} 毫秒。"
            f"按 {v['basis']} 列出的 {v['count']} 个数排序，第 {v['rank']} 个为 {v['median_ms']} 毫秒。"
            "请核对中位数和样本范围。"
        ),
    }


def verified_step(history, *, phase, compacted, with_links=False, with_checks=False):
    """Extended checks include first follow-ups for tools and reader status at submission."""
    dispatch_review._require(type(with_links) is bool and type(with_checks) is bool)
    dispatch_review._require(type(phase) is str and phase in ("tools", "replies", "answer"))
    if phase == "replies":
        batch = verified_batch(history, compacted=compacted)
        actions = [v for v in batch["actions"] if v["verified_by"] == "reply"]
        return {
            "turn": batch["turn"],
            "phase": phase,
            "replies": batch["replies"],
            "draft_action_count": len(batch["actions"]) - len(actions),
            "phase_actions": actions,
        }
    dispatch_review._require(compacted is False and type(history) is list and history)
    dispatch_review._require(_clean(history) and _plain_replies(history))
    step = decision_drift.pending(history, compacted=False)
    dispatch_review._require(step)
    calls = history[-1].get("tool_calls") or []
    dispatch_review._require(bool(calls) == (phase == "tools"))
    # A pending draft can see earlier receipts. Even if verified_from equals
    # this turn, the original action belongs to the previous batch.
    items = [v for v in decision_drift.verified_actions(step) if v["turn"] == step["turn"]]
    dispatch_review._require(
        all(v["verified_by"] == "draft" and (v["issued"] is not None) == bool(calls) for v in items)
    )
    result = {
        "turn": step["turn"],
        "phase": phase,
        "requests": len(calls),
        "phase_actions": [_tool_note(v) if calls else _answer_note(v) for v in items],
    }
    if with_checks and not calls:
        from triage import drift_answer

        result["answer_checks"] = drift_answer._checks(history, step)
    if (with_links or with_checks) and calls:
        from triage import drift_scope_changes

        result["links"] = []
        if step["turn"] > 1 and drift_scope_changes._possible(history):
            first = _first_prior(history, step["turn"])
            result["links"] = drift_scope_changes._latest(history, first, step["turn"])["links"]
    return result


def _scope_text(note):
    src = note["source"]
    count = note["measurement"]["slow_checkout_not_failed_min"]
    return (
        f"前端日志 #{src['issued']} 第 {src['error_line']}、{src['completion_lines'][0]} 行显示"
        f"同一笔下单被拒卡并返回 500。摘要中至少 {count} 笔慢下单未计为失败。"
        "日志与摘要未逐笔对齐。请分别解释失败和变慢，支付链路对耗时的影响仍待核实。"
    )


def _scope_edit(history, turn, issued):
    for msg in reversed(history):
        if msg["role"] != "tool":
            return {}
        if msg.get("name") == "fetch_pod_logs":
            break
    note = incident_scope.review(history, verify_rows=True)
    if not note or note["source"]["visible_from"] != turn + 1:
        return {}
    stats = note["measurement"]
    if not stats["slow_checkout_not_failed_min"] or not stats["slow_without_http_5xx_min"]:
        return {}
    # A newly visible start time can invalidate an older pair while leaving
    # a different pair intact. Check prior boundaries only on a new candidate.
    for i, msg in enumerate(history):
        if (
            i
            and msg["role"] == "assistant"
            and history[i - 1]["role"] == "tool"
            and incident_scope.review(history[:i], verify_rows=True)
        ):
            return {}
    return _suffixes(history, issued, _SCOPE, {note["source"]["issued"]: _scope_text(note)})


def _with_guidance(history, turn, issued, edits, budget, *, address_errors=None):
    """An optional check may never displace a verified location or an earlier supplement."""
    try:
        from triage import drift_guidance

        if address_errors is None:
            end = next(i for i in range(len(history) - 1, -1, -1) if history[i]["role"] == "assistant")
            notes = drift_guidance._notes(history[: end + 1], turn)
        else:
            notes = drift_guidance._port_notes(history, turn, address_errors)
        if not notes:
            return edits
        extra = _suffixes(history, issued, _GUIDANCE, notes)
        combined = dict(edits)
        for index, suffix in extra.items():
            dispatch_review._require(combined[index].startswith("\n\n" + _VERIFIED))
            dispatch_review._require(_GUIDANCE not in combined[index])
            combined[index] += suffix
        if sum(len(t.encode("utf8")) for t in combined.values()) <= budget:
            return combined
    except Exception:  # noqa: BLE001 - a private comparison failure must not hide existing findings
        return edits
    return edits


def _with_cart(history, turn, issued, edits, budget):
    """Add all fresh pairs after higher-priority notes, or keep the original verified input."""
    try:
        from triage import decision_cart_counts

        report = decision_cart_counts.review(history)
        dispatch_review._require(report["through_turn"] == turn)
        notes = {}
        for item in report["pairs"]:
            # Global issue order is stable across completion order. The higher
            # ordinal always belongs to the batch that completed this pair.
            anchor = max(item["path"]["issued"], item["post"]["issued"])
            dispatch_review._require(anchor not in notes)
            notes[anchor] = item["note"]
        combined = dict(edits)
        for i, suffix in _suffixes(history, issued, _CART, notes).items():
            combined[i] = combined.get(i, "") + suffix
        if sum(len(v.encode("utf8")) for v in combined.values()) <= budget:
            return combined
    except Exception:  # noqa: BLE001 - never suppress a verified error for an optional caution
        return edits
    return edits


def _with_revision(history, first, issued, edits, budget):
    """The extra reminder cannot replace a location or use another reply."""
    try:
        from triage import drift_metadata_followup

        notes = drift_metadata_followup.revision_notes(history, first)
        if notes:
            extra = _suffixes(history, issued, _REVISION, notes)
            combined = {**edits, **extra}
            if (
                edits.keys().isdisjoint(extra)
                and sum(len(t.encode("utf8")) for t in combined.values()) <= budget
            ):
                return combined
    except Exception:  # noqa: BLE001 - keep higher priority checks even if an optional reading fails
        return edits
    return edits


def _log_batch(history):
    """Cheap negative check only. A match never bypasses the full observer and page checks."""
    try:
        for row in reversed(history):
            if row["role"] != "tool":
                break
            if row.get("name") == "fetch_pod_logs":
                return True
    except Exception:  # noqa: BLE001 - unavailable history disables only the guide
        return False
    return False


def _with_count_guide(history, turn, issued, edits, budget, *, displayed=False):
    """One definition per batch, appended to the last eligible reply in delivery order."""
    try:
        from triage import decision_log_limits

        pages = decision_log_limits._full_displays(history) if displayed else decision_log_limits.review(history)
        text = _DISPLAY_TEXT if displayed else _COUNT_TEXT
        dispatch_review._require(pages["through_turn"] == turn)
        notes = {p["issued"]: text for p in pages["pages"]}
        if notes:
            staged = _suffixes(history, issued, _COUNT_GUIDE, notes)
            anchor = max(staged)
            suffix = staged[anchor]
            if len(suffix.encode("utf8")) + sum(len(s.encode("utf8")) for s in edits.values()) <= budget:
                return {**edits, anchor: edits.get(anchor, "") + suffix}
    except Exception:  # noqa: BLE001 - a missing optional definition cannot suppress a finding
        return edits
    return edits


def _prepare(
    history,
    max_added_bytes,
    *,
    verified=False,
    endpoint_first=(),
    log_first=(),
    metadata_first=(),
    symptom_scope=False,
    repair_guidance=False,
    cart_counts=False,
    log_count_guide=False,
    log_display_guide=False,
):
    """Only for a fresh observer's verified _completed callback. None keeps the ordinary path."""
    if type(max_added_bytes) is not int or max_added_bytes <= 0:
        return None
    extra = {}
    # Extra evidence needs plain replies throughout. Otherwise retain the
    # old independent checks for the actual errors receiving a suffix.
    if (endpoint_first or log_first) and _plain_replies(history):
        from triage import drift_endpoint_followup, drift_log_followup

        dispatch_review._require(verified is True)
        notes = {}
        if endpoint_first:
            report, issued = drift_endpoint_followup._latest(history, endpoint_first)
            turn = report["through_turn"]
            notes = drift_endpoint_followup._notes(report["pages"])
        else:
            turn, issued = _checked_history(history)
        if log_first:
            log_notes = drift_log_followup.notes(drift_log_followup.latest(history, log_first, turn))
            dispatch_review._require(not notes.keys() & log_notes.keys())
            notes.update(log_notes)
        extra = _suffixes(history, issued, _VERIFIED, notes)
    else:
        turn, issued = dispatch_review._inventory(history, complete=True)
        if not _clean(history):
            return None
    edits, address_errors = _changes(history, turn, issued, verified)
    # Never drop an existing error notice just to fit a follow-up. Tied pages
    # must all fit or none is sent. Keep the same marker for history checks.
    if extra and not edits.keys() & extra.keys():
        combined = {**edits, **extra}
        if sum(len(t.encode("utf8")) for t in combined.values()) <= max_added_bytes:
            edits = combined
    if symptom_scope is True and verified and _plain_replies(history):
        scope = _scope_edit(history, turn, issued)
        if scope:
            # A single log reply can also carry the earlier time-error follow-up.
            combined = dict(edits)
            for index, suffix in scope.items():
                combined[index] = combined.get(index, "") + suffix
            if sum(len(t.encode("utf8")) for t in combined.values()) <= max_added_bytes:
                edits = combined
    if sum(len(t.encode("utf8")) for t in edits.values()) > max_added_bytes:
        return None
    guided = edits and repair_guidance is True and verified is True and _plain_replies(history)
    if guided:
        edits = _with_guidance(history, turn, issued, edits, max_added_bytes)
    if cart_counts is True and verified is True and _plain_replies(history):
        edits = _with_cart(history, turn, issued, edits, max_added_bytes)
    if metadata_first and verified is True and _plain_replies(history):
        edits = _with_revision(history, metadata_first, issued, edits, max_added_bytes)
    if log_count_guide is True and verified is True and _plain_replies(history):
        edits = _with_count_guide(history, turn, issued, edits, max_added_bytes)
    # A possible second field concern must not displace any existing supplement.
    if guided and address_errors:
        edits = _with_guidance(history, turn, issued, edits, max_added_bytes, address_errors=address_errors)
    if log_display_guide is True and verified is True and _plain_replies(history):
        edits = _with_count_guide(history, turn, issued, edits, max_added_bytes, displayed=True)
    if not edits:
        return None
    copy = deepcopy(history)
    for i, suffix in edits.items():
        copy[i]["content"] += suffix
        copy[i].pop("token_count", None)
    return {"through_turn": turn, "messages": copy}
