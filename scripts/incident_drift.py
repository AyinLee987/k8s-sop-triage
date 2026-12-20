"""Bind the earliest supported tool decisions to one local incident, after localization."""

from __future__ import annotations

from scripts import drift_followup, drift_prefix_logs
from triage import (
    decision_drift,
    decision_log_time,
    drift_log_followup,
    drift_metadata_followup,
    drift_prompt,
    grading_feedback,
    holmes_io,
    metadata_receipt,
    query_arguments,
    query_review,
)
from triage.dispatch_review import _require

_LATER_LOGS = "### 后续报错对应的日志补查"


def _receipts(history, archive, required):
    requests, replies = holmes_io.completed_tools(history)
    slots = {row["tool_call_id"]: i for i, row in enumerate(archive, 1)}
    _require(len(requests) == len(slots) == len(archive) and slots.keys() == requests.keys())
    ids = list(requests)
    for n in required:
        _require(type(n) is int and 0 < n <= len(ids))
        key = ids[n - 1]
        _require(query_arguments.receipt_consistent(archive[slots[key] - 1], requests[key], replies[key]))
    drift_followup.bind(history, archive, {"rows": []}, additional=required)
    return {n: slots[ids[n - 1]] for n in required}


def _bind(history, archive, actions, *, checked_slots=None):
    # Never promote a later action (or only the surviving siblings) on a bad receipt.
    required = {n for item in actions for n in (item["issued"], *item.get("prior", ()))}
    slots = _receipts(history, archive, required)
    if checked_slots is not None:
        checked_slots.update(slots)
    return [
        {
            "turn": item["turn"],
            "issued": item["issued"],
            "archive": slots[item["issued"]],
            "kind": item["kind"],
            "verified_from": item["verified_from"],
            "verified_by": item["verified_by"],
            "note": drift_prompt._verified_text(item, earlier=True),
        }
        for item in actions
    ]


def first_tools(raw, entry, *, remaining=None):
    """Use only the publisher's freshly computed queue entry. None is not an empty result."""
    if entry["tools"] not in ("verified", "tool_only"):
        return None
    try:
        _require(not holmes_io.tool_history_problem(raw) and holmes_io.supported_tool_prompt(raw))
        _require(not grading_feedback.verified_assignment(raw))
        _require(not grading_feedback.FIELDS.intersection(raw.get("metadata") or {}))
        history = holmes_io.history(raw)
        _require(history and drift_prompt._clean(history) and drift_prompt._plain_replies(history))
        turns = sum(msg["role"] == "assistant" for msg in history)
        _require(holmes_io.replay_counts_match(raw, turns))
        report = decision_drift.locate(history, compacted=False)
        _require(report and report["turns"] == turns and report["last"] == "answer")
        actions = [item for item in decision_drift.first_verified(report) if item["issued"] is not None]
        if not actions:
            return []
        rows = _bind(history, raw["tool_calls"], actions)
        if remaining is not None:
            try:
                later = [
                    item
                    for item in decision_drift.verified_actions(report)
                    if item["issued"] is not None and item["turn"] > rows[0]["turn"]
                ]
            except Exception:  # noqa: BLE001 - do not lose an already validated earlier location
                return rows
            remaining.extend(later)
        return rows
    except (ValueError, TypeError, KeyError, AttributeError, IndexError, OverflowError, RecursionError):
        return None


def _sources(rows, entry, original):
    covered = {hint["issued"] for hint in entry["hints"]} if original else set()
    return [
        row
        for row in rows
        if row["issued"] not in covered and row["kind"] in ("metadata_path", "literal_log_time")
    ]


def _links(raw, sources, *, first_log_rows_only=False):
    """Retrospective pages only. The sources were frozen and bound before this pass."""
    history, archive = holmes_io.history(raw), raw["tool_calls"]
    logs = drift_log_followup.trace(history, sources)
    if first_log_rows_only:
        # A later first text match is outside the supplemental handoff.
        # Bind all first-row ties before rendering any of them.
        logs = [p for p in logs if p["first_rows"]]
    metadata = drift_metadata_followup.trace(history, sources)
    pages = logs + metadata
    if not pages:
        return []
    required = {n for p in pages for n in (p["prior_issued"], p["issued"])}
    slots = _receipts(history, archive, required)
    requests, replies = holmes_io.completed_tools(history)
    keys = list(requests)
    for p in pages:
        _require(p["prior_turn"] < p["turn"] < p["visible_from"])
        p["archive"] = slots[p["issued"]]
        _require(archive[p["archive"] - 1]["result"]["status"] == "success")
    for p in logs:
        source = archive[slots[p["prior_issued"]] - 1]["result"]
        _require(source["status"] == "error" and source["error"] == decision_log_time._ERROR)
    for p in metadata:
        if p["projection"] == "not_projected" and p["state"] == "nonempty":
            key = keys[p["issued"] - 1]
            fn = requests[key]["function"]
            p["other_verified"] = metadata_receipt.other_revision_rows(
                query_review._object(fn["arguments"]), replies[key], fn["name"]
            )
    return sorted(pages, key=lambda p: (p["issued"], p["prior_issued"]))


def _addition(rows, entry, original):
    if not rows:
        return ""
    turn = rows[0]["turn"]
    if original:
        # Do not outrank an earlier hint, duplicate an existing batch, or
        # discard siblings just because one of the ties has an older hint.
        covered = {h["issued"] for h in entry["hints"] if h["turn"] == turn}
        if any(h["turn"] < turn for h in entry["hints"]) or all(row["issued"] in covered for row in rows):
            return ""
    lines = [
        f"## 先核对第 {turn} 轮的工具请求",
        "",
        "以下按留存记录中的发出轮次定位。同轮请求并列，不能据此认定误诊原因。",
        "",
    ]
    for row in rows:
        source = f"归档 #{row['archive']}"
        if row["verified_by"] == "reply":
            source += f"，第 {row['verified_from']} 轮可见回包"
        lines.append(f"- {row['note']}（{source}）")
    if entry["tools"] == "tool_only" and not original:
        lines.extend(["", "这里只核对工具记录，最终答复仍需人工确认。"])
    if original:
        lines.extend(["", "下方的“最早”只比较有工具提示的回包，按结果可见轮次排序。"])
    return "\n".join(lines) + "\n"


def _metadata_text(page):
    field = {"replicasets": "ReplicaSet 发布序号", "endpointslices": "EndpointSlice 服务标签"}[
        page["resource"]
    ]
    if page["projection"] == "not_projected":
        text = ("本页有数据。" if page.get("other_verified") else "") + f"查询没有选取 {field}。"
    elif page["state"] == "diagnostic":
        text = f"查询报错，未核实 {field}。"
    elif page["state"] == "empty":
        text = f"结果为空，未核实 {field}。"
    elif values := page.get("values"):
        text = f"{field}在 {values['rows']} 行中有 {values['nonblank']} 行非空。"
        if not values["named"]:
            text += "未核实直接输出的对象名。"
    else:
        text = f"未核实 {field} 的值。"
    if page.get("selected"):
        text += "另按名称筛选。"
    return text


def _comparison(page):
    if "shown" in page:
        return drift_log_followup._comparison(page) + drift_prefix_logs.window_note(page)
    text = "选择器有变化。" if page["changed_selectors"] else "选择器参数相同。"
    if page["original_filter"]:
        text += "原表另有整行筛选。"
    return text


def _render(pages, *, earlier=None):
    if not pages:
        return ""
    by_page = {}
    for page in pages:
        by_page.setdefault(page["issued"], []).append(page)
    lines = [_LATER_LOGS if earlier is not None else "### 后查取到了什么", ""]
    if earlier is not None:
        lines.extend(["每条时间报错只列最早能核验的非空页，同轮回包并列。", ""])
    for n, group in by_page.items():
        p = group[0]
        heading = f"第 {p['turn']} 轮发出 #{n}（归档 #{p['archive']}，第 {p['visible_from']} 轮可见）"
        if "shown" in p:
            detail = f"同名 Pod 日志展示 {p['shown']:,}/{p['available']:,} 行。"
        else:
            # A common page can be comparable to one source but not another.
            # Do not borrow a field count from a different selector comparison.
            detail = ""
        if earlier is not None and n in earlier:
            lines.append(f"- 参见上方发出 #{n} 的日志页。")
        else:
            lines.append(f"- {heading}。{detail}")
        for source in group:
            result = (_metadata_text(source) if "projection" in source else "") + _comparison(source)
            lines.append(f"  - 对照发出 #{source['prior_issued']} 的原请求。{result}")
    if any("shown" in p for p in pages):
        lines.extend(["", "同名不保证是同一实例。原时间窗无效，只核对展示行，无法确认时间覆盖。"])
    if any("projection" in p for p in pages):
        lines.extend(["", "这里只对照后续同类 jq 的取值，不能确认前后是同一批对象。"])
    lines.extend(["", "这些后查不能证明 Agent 主动纠错，未列出后查也不代表没有改过。"])
    return "\n".join(lines) + "\n"


def _followup(raw, rows, entry, original, *, shown=None):
    sources = _sources(rows, entry, original)
    if not sources:
        return ""
    pages = _links(raw, sources)
    text = _render(pages)
    if shown is not None and text:
        shown.update(p["issued"] for p in pages if "shown" in p)
    return text


def _remaining(raw, actions, entry, original, *, shown=None):
    """A separate retrospective list. Preserve every tie and any earlier, independently issued note."""
    covered = {h["issued"] for h in entry["hints"]} if original else set()
    missing = [a for a in actions if a["issued"] not in covered]
    if not missing:
        return ""
    turns = sorted({a["turn"] for a in missing})
    keep = set()
    remaining = 12
    for turn in turns[:3]:
        count = sum(a["turn"] == turn for a in missing)
        if count > remaining:
            break
        keep.add(turn)
        remaining -= count
    # Validate even the siblings covered elsewhere. Never promote a surviving subset after a bad binding.
    batch = [a for a in actions if a["turn"] in keep]
    if not batch:
        return "## 后续还要核对的工具请求\n\n首个补充批次超过 12 项，未展开。\n"
    history = holmes_io.history(raw)
    checked = {}
    rows = _bind(history, raw["tool_calls"], batch, checked_slots=checked)
    lines = [
        "## 后续还要核对的工具请求",
        "",
        "只补上前面未列为问题的请求。同轮并列，先后顺序不能说明因果。",
        "",
    ]
    times = []
    for action, row in zip(batch, rows, strict=True):
        if row["issued"] in covered:
            continue
        detail = row["note"]
        if row["verified_by"] == "reply":
            detail += f"第 {row['verified_from']} 轮才看到依据。"
        if action["kind"] == "literal_log_time":
            times.append(row)
            detail += "不要直接删掉时间条件，范围可能扩大。"
            if prior := action.get("prior"):
                for n in prior:
                    result = raw["tool_calls"][checked[n] - 1]["result"]
                    _require(result["status"] == "error" and result["error"] == decision_log_time._ERROR)
                refs = "、".join(f"#{n}" for n in prior)
                detail += (
                    f"第 {action['prior_visible_from']} 轮已见发出 {refs} 的同字段时间报错。只对照参数格式。"
                )
        lines.append(f"- {detail}（归档 #{row['archive']}）")
    if len(turns) > len(keep):
        lines.extend(["", f"此处仅列前 {len(keep)} 批，另有 {len(turns) - len(keep)} 批未展开。"])
    warnings = "\n".join(lines) + "\n"
    if not times:
        return warnings
    try:
        pages = _links(raw, times, first_log_rows_only=True)
        return warnings + ("\n" + _render(pages, earlier=shown or set()) if pages else "")
    except Exception:  # noqa: BLE001 - preserve all previously verified warnings
        return warnings


def overview(raw, entry, original):
    """Only enrich the single local overview. A failed check must not suppress it."""
    try:
        remaining = []
        rows = first_tools(raw, entry, remaining=remaining)
        extra = _addition(rows, entry, original)
    except Exception:  # noqa: BLE001 - this optional local check cannot suppress the existing review
        return original
    if not rows or not (extra or original):
        return original
    shown = set()
    if extra:
        try:
            later = _followup(raw, rows, entry, original, shown=shown)
        except Exception:  # noqa: BLE001 - a bad later receipt must not withdraw the earlier evidence
            later = ""
        if later:
            extra += "\n" + later
    primary = "\n".join(part for part in (extra, original) if part)
    try:
        more = _remaining(raw, remaining, entry, original, shown=shown)
    except Exception:  # noqa: BLE001 - fail closed on the supplemental list alone
        more = ""
    return primary + ("\n" + more if more else "")
