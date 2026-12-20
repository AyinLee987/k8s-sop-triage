"""Single-incident local landing page, with no copied transcript or raw proposal."""

from __future__ import annotations

import re

from triage import (
    cfs_citations,
    currency_timing,
    decision_columns,
    decision_previews,
    dispatch_review,
    grading_feedback,
    holmes_io,
    incident_latency,
    incident_payment,
    log_pages,
    reported_series,
    restart_claim,
    reviewer,
    tool_followup,
    visible_claims,
    visible_failures,
    wording,
)

TOOL_SUMMARY = "**有工具请求需要核对。** 下方的工具提示单独列出，不计入轨迹规则提示数。"


def _when(trace, calls, numbers=None):
    parts = []
    for call in sorted(set(calls)):
        event = trace["events"][call - 1]
        first = event["visible_from"]
        seen = f"第 {first} 轮可见" if first and first <= trace["turns"] else "未确认何时可见"
        label = _receipt(call, numbers) if numbers and call in numbers else f"归档调用 #{call}"
        parts.append(f"{label}（第 {event['turn']} 轮发起，{seen}）")
    return "、".join(parts)


def _log_ordinals(raw):
    """Map archive position to issue and reply order, never to transcript identifiers."""
    try:
        requests, replies = holmes_io.completed_tools(holmes_io.evidence_history(raw))
        calls = [c["tool_call_id"] for c in raw["tool_calls"]]
        if len(calls) != len(requests) or set(calls) != requests.keys():
            return {}
    except (KeyError, TypeError, ValueError):
        return {}
    sent = {key: i for i, key in enumerate(requests, 1)}
    received = {key: i for i, key in enumerate(replies, 1)}
    return {n: (sent[key], received[key]) for n, key in enumerate(calls, 1)}


def _receipt(call, numbers):
    if call not in numbers:
        return f"归档调用 #{call}"
    sent, received = numbers[call]
    return f"发出 #{sent}，回包 #{received}，归档调用 #{call}"


def _contradictions(notes, trace, numbers, draft):
    # The publisher collected both views from the same record. Only surface a
    # witness when the existing finding identifies the same field and call.
    rows = []
    for item in (notes.get("coverage") or {}).get("items", []):
        if fact := item.get("counterexample"):
            rows.append((item["claim"], fact, "排除理由"))
    for item in (notes.get("assertions") or {}).get("items", []):
        if item["state"] == "refuted":
            rows.append((item["claim"], item, "排除理由末尾的日志标记"))
    screen = {
        (f["claim"], tuple(f["calls"])) for f in trace["findings"] if f["code"] == "visible_log_conflict"
    }
    shown = {
        (e["field"].removesuffix(".why"), tuple(e["calls"]))
        for e in (draft or {}).get("edits", [])
        if e["code"] == "visible_log_conflict"
    }
    groups = {}
    for claim, fact, kind in rows:
        call = fact["call"]
        key = (claim, (call,))
        if key not in screen or call not in numbers or key in shown:
            continue
        event = trace["events"][call - 1]
        if event["visible_from"] != fact["visible_from"] or not 0 < fact["visible_from"] <= trace["turns"]:
            continue
        detail = (
            f"{_receipt(call, numbers)}。第 {event['turn']} 轮发起，第 {fact['visible_from']} 轮可见。"
            f"{visible_claims.statement(fact)}。可核对{visible_failures.location(fact)}。"
        )
        groups.setdefault((kind, detail), []).append(f"`{claim}.why`")
        shown.add(key)
    if not groups:
        return [], shown
    lines = ["## 哪些排除理由与已展示的日志矛盾", ""]
    for (kind, detail), fields in groups.items():
        lines.append(f"- 第 {trace['turns']} 轮{kind} {'、'.join(fields)}。{detail}")
    lines.extend(["", "只核对该页的记录。故障时段和服务根因仍需独立验证。", ""])
    return lines, shown


def _checks(trace, shown, numbers):
    findings = [
        f
        for f in trace["findings"]
        if f["code"] != "visible_log_conflict" or (f["claim"], tuple(f["calls"])) not in shown
    ]
    if not findings:
        return []
    lines = ["## 仍需核实", ""]
    for item in findings[:3]:
        title, step = reviewer.GUIDE[item["code"]]
        field = f" · `{item['claim']}`" if item["claim"] else ""
        lines.append(f"- **{title}**{field}。{step.rstrip('。')}。")
        if item["calls"]:
            lines.append("  关联调用 " + _when(trace, item["calls"][:3], numbers) + "。")
    if len(findings) > 3:
        lines += ["", f"其余 {len(findings) - 3} 项见完整复核。"]
    return lines + [""]


def _coverage(view, numbers):
    pages = {}
    fields = {}
    for item in view["items"]:
        for page in item["pages"]:
            pages[page["call"]] = page
            fields.setdefault(page["call"], []).append(f"`{item['claim']}.why`")
    if not pages:
        return []
    lines = ["## 用来排除服务的日志展示了多少", ""]
    ordered = sorted(pages.items(), key=lambda pair: (pair[1]["visible_from"], pair[0]))
    for call, page in ordered[:3]:
        prefix = (
            f"- 第 {view['report_turn']} 轮 {'、'.join(fields[call])}。"
            f"{_receipt(call, numbers)}，第 {page['visible_from']} 轮可见。"
        )
        if "repeat_of" in page:
            lines.append(prefix + f"参数、可见行和计数与 #{page['repeat_of']} 相同。")
            continue
        before, available = page["before_filtering"], page["available"]
        if before > available:
            prefix += f"工具报告筛选前 {before} 行，筛选后 {available} 行，少了 {before - available} 行。"
        if page.get("literal_exclude"):
            prefix += "排除条件为字符串 null，可能滤掉含该字样的日志。"
        shown, omitted = page["shown"], page["omitted"]
        display = (
            f"本页展示 {shown} 行，另省略 {omitted} 行。" if omitted else f"筛选结果中的 {shown} 行均已展示。"
        )
        lines.append(prefix + display)
    if len(ordered) > 3:
        lines.append(f"- 其余 {len(ordered) - 3} 次调用见下方明细。")
    lines.extend(
        ["", "各页可能重叠，行数不能相加，也不能当作请求数。[核对筛选条件及各页计数](coverage.md)", ""]
    )
    return lines


def _currency(raw, trace, note, numbers):
    """Show only the intersection of the verified archive and the visible pending history."""
    if not note or not numbers:
        return []
    try:
        if (
            grading_feedback.FIELDS.intersection(raw)
            or not holmes_io.replay_counts_match(raw, trace["turns"])
            or not holmes_io._same_json(note, currency_timing.inspect(raw, trace))
        ):
            return []
        messages = holmes_io.history(raw)
        if not messages or messages[-1].get("content") != raw.get("result", raw.get("analysis")):
            return []
        review = decision_previews.inspect(messages, scope="answer", evidence=True)
        if not review or not (pair := review.get("currency_pair_check")):
            return []
        fields = [f"{note['claim']}.evidence.{note[k]}" for k in ("home_evidence", "overlap_evidence")]
        if (
            pair["fields"] != fields
            or pair["turn"] != note["report_turn"]
            or pair["context_from"] != note["context_from"]
            or pair["list_line"] != note["home_list_line"]
            or pair["converted_line"] != note["home_gap_lines"][-1]
            or pair["pair"]["distance_ns"] / 1e6 != note["order_to_home_ms"]
        ):
            return []
        for key in ("order", "home"):
            ends = note[key + "_lines"]
            if pair["pair"][key] != [ends[0], ends[-1]]:
                return []
        for key, ref in pair["sources"].items():
            source = note[key]
            if (
                numbers.get(source["call"]) != (ref["issued"], ref["returned"])
                or ref["visible_from"] != source["visible_from"]
                or ref["omitted"] != source["omitted"]
            ):
                return []
        fe = note["frontend"]["call"]
        return [
            "## 所举的首页和下单没有同时发生",
            "",
            (
                f"第 {pair['turn']} 轮的 `{fields[0]}` 和 `{fields[1]}` 可用第 {pair['context_from']} 轮已收齐的三页核对。"
                f"按同一前端时钟，{_receipt(fe, numbers)} 第 {note['order_lines'][-1]} 行下单结束，"
                f"{note['order_to_home_ms']:.3f} 毫秒后，第 {note['home_lines'][0]} 行首页才开始。"
                "仍可能有未展示的并发首页。跨服务记录无法确定等待位置。[查看三页证据](currency.md)"
            ),
            "",
        ]
    except dispatch_review._INVALID:
        return []


def _restart(raw, trace):
    """Bind the possible source to the archive without changing the diagnostic or its draft."""
    try:
        if (
            trace["state"] not in ("review", "no_flags")
            or grading_feedback.FIELDS.intersection(raw)
            or grading_feedback.FIELDS.intersection(raw.get("metadata") or {})
            or not holmes_io.supported_tool_prompt(raw)
            or not holmes_io.replay_counts_match(raw, trace["turns"])
        ):
            return []
        messages = holmes_io.history(raw)
        if not messages or messages[-1].get("content") != raw.get("result", raw.get("analysis")):
            return []
        # The common negative case should not need another full decision replay.
        pending = {k: v for k, v in messages[-1].items() if k != "token_count"}
        note = restart_claim.review(messages[:-1], pending)
        if not note or note["turn"] != trace["turns"] or holmes_io.tool_history_problem(raw):
            return []
        review = decision_previews.inspect(messages, scope="answer", evidence=True)
        if (
            not review
            or review["last"] != "answer"
            or review["turns"] != note["turn"]
            or not holmes_io._same_json(review.get("restart_check"), note)
        ):
            return []
        row = note["table"]
        numbers = _log_ordinals(raw)
        (call,) = [k for k, v in numbers.items() if v == (row["issued"], row["returned"])]
        events = log_pages.reviewed_events(raw, trace, {})
        if not events:
            return []
        event = events[call - 1]
        if (
            event["tool"] != "kubernetes_tabular_query"
            or event["status"] != "success"
            or event["turn"] != row["turn"]
            or event["visible_from"] != row["visible_from"]
            or row["visible_from"] > note["turn"]
        ):
            return []
        requests, replies = holmes_io.completed_tools(messages)
        cid = raw["tool_calls"][call - 1]["tool_call_id"]
        params = decision_columns.table_args(requests[cid])
        if not params or not tool_followup._verified(raw, requests, replies, call, params):
            return []
        return [
            "## 重启计数覆盖了哪些容器",
            "",
            restart_claim.describe(note) + f"对应归档调用 #{call}。",
            "",
        ]
    except dispatch_review._INVALID:
        return []


def markdown(
    raw, trace, draft, notes, *, ticket, matrix=None, conflict=False, tool_note="", saved_sample=False,
    alert_note="",
):
    """Build inside the publisher, with the same transient sample as the draft."""
    if type(ticket) is not str or not re.fullmatch(r"[0-9a-f]{32}", ticket):
        raise ValueError("invalid review ticket")
    details = f"[查看完整复核]({ticket}/review.md)"
    lines = ["# 本次排障复核", ""]
    if trace["state"] == "record_only":
        return "\n".join([*lines, "本次只记录告警，没有运行诊断。", "", details, ""])
    if tool_note:
        lines.extend([TOOL_SUMMARY, ""])
    count = 0
    if draft:
        # Re-derive the candidate while private measurements are still available.
        # Never serialize before/after fields or let the overview authorize edits.
        preview = wording.preview(raw, draft, matrix=matrix, route_conflict=conflict)
        count = len(preview["fields"])
    lines.extend(
        [
            (
                f"共 {trace['turns']} 轮，调用工具 {len(trace['events'])} 次。"
                f"局部修订建议 {count} 处，轨迹规则提示 {len(trace['findings'])} 项。"
            ),
            "",
            details,
            "",
        ]
    )
    if conflict:
        lines += ["本次监控样本核对未通过，已暂停依赖这份监控统计的修订。", ""]
    if trace["state"] == "abstain":
        lines += ["请先核查记录完整性和最终答复，暂缓生成局部修订。", ""]
    elif not count:
        lines += ["没有可单独修订的文字。仍需独立验证诊断结论。", ""]
    if tool_note:
        lines += [tool_note.rstrip(), ""]
    numbers = _log_ordinals(raw) if notes["coverage"] or notes.get("assertions") else {}
    if currency := notes.get("currency"):
        lines += _currency(raw, trace, currency, numbers or _log_ordinals(raw))
    lines += _restart(raw, trace)
    if draft:
        lines += [wording.markdown(draft).rstrip(), ""]
        calls = {i for edit in draft["edits"] for i in edit.get("calls", [])}
        if calls:
            lines += ["### 哪一轮能看到这些依据", "", _when(trace, calls, numbers) + "。", ""]
        if not conflict and (scope := incident_latency.inspect(raw, trace, draft)):
            lines += [incident_latency.markdown(scope), ""]
        if any(e.get("basis") == "sample.matrix" for e in draft["edits"]):
            if saved_sample:
                lines += [
                    "交叉计数取自采集时保存的本地汇总。本次只核对报告、可见调用和计数，未逐笔重查原始样本。",
                    "",
                ]
            else:
                lines += ["上面的交叉计数已在生成本页时用同轮样本复验。", ""]
            lines += ["日后重建草稿需提供同一份采集汇总目录，不能仅凭本页或复核包内的副本。", ""]
    if alert_note and not conflict and not saved_sample:
        lines += [alert_note, ""]
    contradictions, shown = _contradictions(notes, trace, numbers, draft)
    lines += contradictions
    if notes["coverage"]:
        lines += _coverage(notes["coverage"], numbers)
    if notes["series"]:
        lines += [reported_series.markdown(notes["series"]).rstrip(), ""]
    if payment := incident_payment.inspect(raw, trace):
        lines += [incident_payment.markdown(payment).rstrip(), ""]
    if citations := cfs_citations.inspect(raw, trace):
        lines += [cfs_citations.markdown(citations), ""]
    lines += _checks(trace, shown, numbers)
    lines += ["原报告未改动。本页只供本地核对，不会发送请求或执行修复。", ""]
    return "\n".join(lines)
