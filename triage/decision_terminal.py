"""Questions at handoff, kept separate from proved local contradictions.

The arrival of supporting logs is never itself a decision to draw an
inference. No corrected JSON, report text or source row leaves this module.
"""

from __future__ import annotations

from triage import catalog_answer, decision_format, decision_shipper, dispatch_review


def _shipper(history, message, decision):
    check = decision_shipper.review(history, message)
    if not check:
        return None
    page = check["page"]
    refs = [page, *check["overlaps"]]
    dispatch_review._require(all(0 < r["turn"] < r["visible_from"] <= decision["turn"] for r in refs))
    return {
        **decision,
        "kind": "check_shipper_count",
        "prior": sorted(r["issued"] for r in refs),
        "source_visible": page["visible_from"],
        "check": check,
    }


def review(history, message, turn):
    """Accept a single verified terminal decision, with no future tool results."""
    if len(message["content"]) > 131072:
        return None
    status = decision_format.inspect(message)
    if not status:
        return None
    decision = {"turn": turn, "issued": None}
    if status["final"] == "malformed":
        if status["framing"] not in ("multiple", "fenced") and not message["content"].lstrip().startswith(
            "{"
        ):
            return None
        # A suggested punctuation site is not an unambiguous repair.
        suggestion = status["punctuation"] or {}
        return {
            **decision,
            "kind": "unreadable_report",
            "locations": suggestion.get("locations", []),
            "ambiguous_pairs": suggestion.get("ambiguous_pairs", []),
        }
    if status["final"] == "nonfinal":
        return {**decision, "kind": "text_after_report"}
    if status["final"] != "complete" or not history:
        return None
    note = catalog_answer.review(history, message, standalone_route=True)
    if not note:
        return _shipper(history, message, decision)
    # Keep the evidence time and the submission time as separate coordinates.
    refs = [note[k] for k in ("image", "lists", "frontend") if k in note]
    dispatch_review._require(
        note["turn"] == turn
        and all(0 < r["turn"] < r["visible_from"] <= turn for r in refs)
        and max(r["visible_from"] for r in refs) == note["visible_from"]
    )
    return {
        **decision,
        "kind": "check_recommendation_" + note["kind"],
        "prior": sorted(r["issued"] for r in refs),
        "source_visible": note["visible_from"],
        "check": note,
    }


def describe(issue):
    step = f"第 {issue['turn']} 轮提交。"
    if issue["kind"] == "unreadable_report":
        note = "本地解析器读不出最终结构。"
        if sites := issue["locations"]:
            site = sites[0]
            note += f"可先核对第 {site['line']} 行第 {site['column']} 列的标点。"
        if issue["ambiguous_pairs"]:
            note += "分项边界有歧义。"
        return step + note + "保留原文，先核实结构再讨论诊断。"
    if issue["kind"] == "check_shipper_count":
        check = issue["check"]
        page = check["page"]
        rows = page["lines"]
        where = "第 " + "、".join(map(str, rows)) + " 行" if len(rows) <= 8 else "已展示的记录"
        note = (
            f"{check['field']} 写了 {check['stated']} 次 collector busy。"
            f"第 {page['visible_from']} 轮可见的 #{page['issued']} 中，{where}有 {len(rows)} 个不同告警批次。"
        )
        if overlaps := check["overlaps"]:
            other = min(overlaps, key=lambda r: (r["visible_from"], r["issued"]))
            note += (
                f"第 {other['visible_from']} 轮可见的 #{other['issued']} 有 {other['same_rows']} 条与该页完全重复，"
                "不能累加。"
            )
        return step + note + "仅涉及日志采集容器，请核实统计时段和是否只计新增批次。"
    if issue["kind"] == "text_after_report":
        return step + "结构化报告后还有正文。请确认最终版本，不能推断诊断有错。"
    return (
        step + f"第 {issue['source_visible']} 轮起能看到相关证据。" + catalog_answer.describe(issue["check"])
    )
