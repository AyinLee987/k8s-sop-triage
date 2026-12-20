"""Pin a latency wording check to the exact visible failure rows and the original archive."""

from __future__ import annotations

import re

from triage import (
    cart_claim,
    cart_exclusion_retry,
    cart_request_review,
    claim_focus,
    decision_review,
    decision_scope,
    dispatch_review,
    drift_log_followup,
    grading_feedback,
    holmes_io,
    incident_payment,
    tool_coach,
)


def _filter_check(history, ref, note):
    """Require positive evidence for the displayed rows. Never run a saved regex."""
    matches = [
        (req, reply)
        for pos, req, reply in tool_coach._arrivals(history, latest_only=False)
        if all(pos[k] == ref[k] for k in ("turn", "issued", "visible_from"))
    ]
    (pair,) = matches
    params, body, text, counts = cart_request_review._page(*pair)
    if drift_log_followup.displayed(params, body, counts, quoted=True):
        return text, None
    # Some older filters mix status digit classes with words. Only the narrower
    # cart checker has a positive witness for every row in these responses.
    if note.get("unpaired") != ref["count"]:
        return None, None
    plan = cart_exclusion_retry.plan(params, body)
    if (
        not plan
        or plan["action"] != "preview"
        or plan["unpaired"] != ref["count"]
        or plan["shown"] != note["shown"]
    ):
        return None, None
    return text, plan["excluded"]


def _clock_matches(messages, note, text):
    """A quoted second can veto a location. It never proves sample membership."""
    if note["kind"] != "http_500_burst":
        return True
    report = cart_claim._report(decision_review._unsigned_message(messages[-1]))
    item = report["root_causes"][int(note["field"].split(".")[1])]
    clocks = re.findall(r"[0-9]{2}:[0-9]{2}:[0-9]{2}", item["explains"])
    if not clocks:
        return True
    (clock,) = clocks
    lines = text.splitlines()
    for position in note["completion_lines"]:
        line = lines[position - 1]
        row = holmes_io.parse_object(line[line.index("{") :])
        stamp = row["timestamp"]
        if not stamp.endswith(("Z", "+00:00")) or stamp[11:19] != clock:
            return False
    return True


def _location(messages, check, ref):
    history = messages[:-1]
    note = decision_scope.evidence(history, check)
    text, excluded = _filter_check(history, ref, note)
    if not text or not _clock_matches(messages, note, text):
        return None, None
    return {
        **note,
        "archive": ref["call"],
        "issued_turn": ref["turn"],
        "returned": ref["returned"],
        "excluded": excluded,
        "slow_checkout_not_failed_min": check["measurement"]["slow_checkout_not_failed_min"],
    }, text


def inspect(raw, trace, draft):
    """Cross-check the original pre-submit question with the independent local wording edit."""
    try:
        if (
            not draft
            or trace["state"] not in ("review", "no_flags")
            or raw.get("record_only")
            or grading_feedback.FIELDS.intersection(raw)
            or not holmes_io.replay_counts_match(raw, trace["turns"])
        ):
            return None
        edits = [e for e in draft["edits"] if e["code"] == "latency_contribution"]
        if len(edits) != 1:
            return None
        edit = edits[0]
        messages = holmes_io.history(raw)
        if not messages or messages[-1].get("content") != raw.get("result", raw.get("analysis")):
            return None
        decision = decision_review.review(messages)
        check = decision.get("symptom_check")
        if decision["state"] != "answer" or not check:
            return None
        focus = claim_focus.project(raw)
        if focus["state"] != "separated":
            return None
        failure = focus["failure"]
        stats = focus["complaint"]
        if (
            not trace["turns"] == check["turn"] == draft["report_turn"] == failure["report_turn"]
            or not failure["field"] == edit["field"] == check["field"]
            or failure["reported_service"] != check["reported_service"]
            or failure["calls"] != edit["calls"]
            or failure["sample"] != edit["basis"]
            or failure["support_visible_from"] != edit["visible_from"]
            or any(stats.get(k) != v for k, v in check["measurement"].items())
        ):
            return None
        bind = incident_payment._log_binder(raw, messages, trace, check["turn"])
        if not bind:
            return None
        ref = bind(check["source"])
        if any(ref[k] != failure[k] for k in ("call", "visible_from", "count", "kind", "path")):
            return None
        return _location(messages, check, ref)[0]
    except dispatch_review._INVALID:
        return None


def markdown(note):
    if not note:
        return ""
    rows = note["completion_lines"]
    if note["kind"] == "card_rejection":
        failure = f"拒卡错误在第 {note['error_line']} 行，第 {rows[0]} 行是同一请求的下单 500。"
        action = "先按请求核对拒卡和监控失败是否对应，再查成功下单的耗时。"
        if note.get("poll", {}).get("matched"):
            action = "这笔下单失败与样本中的完成记录一致，仍需另查成功下单的耗时。"
    else:
        positions = (
            f"{rows[0]} 至 {rows[-1]}" if rows[-1] - rows[0] + 1 == len(rows) else "、".join(map(str, rows))
        )
        failure = (
            f"第 {positions} 行是 {len(rows)} 笔购物车 500，同页有 {note['unpaired']} 笔未配到请求错误行。"
        )
        action = "先按这些请求的编号核对开始、错误和完成行，再与监控时段比对。"
    if note["omitted"]:
        failure += f"本页另有 {note['omitted']} 行未展示。"
    if note["excluded"] is not None:
        failure += (
            f"筛选时排除了 {note['excluded']} 行，无法从数量推断删掉了哪些请求。"
            "排除词 ping 也会匹配 shipping，单独调高展示上限无法找回被排除的行。"
        )
    return "\n".join(
        [
            "### 复核次因对延迟的贡献",
            "",
            (
                f"第 {note['turn']} 轮的 `{note['field']}` 将贡献写为零。"
                f"前端日志在第 {note['issued_turn']} 轮发出，第 {note['visible_from']} 轮起可见"
                f"（发出 #{note['issued']}，返回 #{note['returned']}，归档 #{note['archive']}）。"
            ),
            "",
            failure,
            "",
            (
                f"监控摘要有 {note['slow']} 个慢请求和 {note['http_5xx']} 个 5xx，"
                f"其中至少 {note['slow_checkout_not_failed_min']} 笔下单慢且未计为失败。"
                f"{action}现有记录不足以确认贡献为零。"
            ),
        ]
    )
