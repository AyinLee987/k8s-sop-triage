"""Private wording preview for one exact secondary latency assertion.

Require a host-provided initial question, an unmodified visible transcript
and the original pending answer. Never send or rewrite a provider message.
"""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import dataclass, field

from triage import (
    cart_claim,
    decision_scope,
    dispatch_review,
    holmes_io,
    latency_claim,
    symptom_scope,
    trajectory,
)


@dataclass(frozen=True)
class Preview:
    summary: dict
    report: dict = field(repr=False)


def _replacement(statement, source, measurement):
    """Describe the two observations separately. Never assign them to the same request."""
    target = statement.target
    if statement.kind in ("card", "card_counts"):
        lead = "。"
        if statement.kind == "card_counts":
            p, q = statement.rates
            lead = (
                f"监控摘要中，{measurement['requests']} 个请求有 1 个 5xx（{p}%），"
                f"{measurement['orders']} 笔下单有 1 笔失败（{q}%）。"
                "前端日志中有一笔下单遇到拒卡并返回 500。"
            )
        return lead + f"仍需逐笔核对拒卡请求与监控记录。现有证据无法量化拒卡对{target}的影响。"
    if statement.kind in ("cart", "cart_counts"):
        lead = (
            "。"
            if statement.kind == "cart_counts"
            else f"前端日志显示 {source['count']} 笔 GET /cart 返回 500。"
        )
        return lead + (
            "监控摘要计入的 5xx 为零。还需核对这些请求是否落在监控窗口内，"
            f"现有证据无法量化它们对{target}的影响。"
        )
    return None


def preview(history, pending, *, prompt):
    """Suggest only one field in the decoded report; a human must review surrounding prose."""
    try:
        if type(prompt) is not str or not prompt.strip():
            return None
        note = decision_scope.review(history, pending)
        if not note:
            return None
        report = cart_claim._report(pending)
        # Use the question actually supplied by the host. A summary extracted
        # from a later log or concatenated across turns is not an initial input.
        record = {"prompt": prompt, "messages": [*history, pending], "result": pending["content"]}
        if not holmes_io._same_json(report, trajectory.parse_report(record)):
            return None
        source = note["source"]
        facts = {
            "claim": note["field"].removesuffix(".explains"),
            "kind": source["kind"],
            "path": source["path"],
            "method": "POST" if source["kind"] == "card_rejection" else "GET",
            "failed": {"count": source["count"]},
        }
        statement = latency_claim.identify(record, facts)
        if not statement:
            return None
        replacement = _replacement(statement, source, symptom_scope.monitor(record))
        if not replacement:
            return None
        index = int(note["field"].split(".")[1])
        original = report["root_causes"][index]["explains"]
        revised = original[: statement.start] + replacement + original[statement.end :]
        candidate = deepcopy(report)
        candidate["root_causes"][index]["explains"] = revised
        decoded = trajectory.parse_report(
            {"result": json.dumps(candidate, ensure_ascii=False, allow_nan=False)}
        )
        if (
            not holmes_io._same_json(decoded, candidate)
            or revised == original
            or symptom_scope.ZERO.search(revised)
        ):
            return None
        decoded["root_causes"][index]["explains"] = original
        if not holmes_io._same_json(report, decoded):
            return None
        return Preview(
            {
                "version": 1,
                "state": "preview",
                "field": note["field"],
                "kind": statement.kind,
                "issued": source["issued"],
                "returned": source["returned"],
                "visible_from": source["visible_from"],
                "turn": note["turn"],
            },
            candidate,
        )
    except dispatch_review._INVALID:
        return None
