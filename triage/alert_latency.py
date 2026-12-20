"""Locate an explicit latency claim in a receiver investigation using its transient final poll."""

from __future__ import annotations

import re
from datetime import datetime

from triage import (
    checkout_cross,
    decision_review,
    decision_scope,
    dispatch_review,
    grading_feedback,
    holmes_io,
    incident_latency,
    incident_payment,
    latency_claim,
    observation_stats,
    population_ranks,
    remediate,
    request_sample,
    reviewer,
    route_prompt,
    sample_match,
    symptom_scope,
    traffic_scope,
    trajectory,
)

_DESCRIPTION = re.compile(
    r"最近 2 分钟有效的用户请求记录中，([0-9]{1,3}(?:\.[0-9]+)?)% 耗时达到或超过 180 毫秒。"
)


def _single_slow(raw, build_prompt):
    # The receiver stores the admitted firing subset. It cannot say what was
    # firing before or after it, or whether the user experienced failures.
    (alert,) = raw["alerts"]
    labels = alert["labels"]
    annotations = alert["annotations"]
    percentage = _DESCRIPTION.fullmatch(annotations["description"])
    start = datetime.fromisoformat(alert["startsAt"])
    return (
        raw["namespace"] == labels["namespace"] == "boutique"
        and set(alert) == {"labels", "annotations", "startsAt", "fingerprint"}
        and labels["alertname"] == "BoutiqueSlowRequests"
        and labels["service"] == "frontend"
        and labels["severity"] == "warning"
        and alert["startsAt"].endswith("Z")
        and start <= datetime.fromisoformat(raw["started_at"]) <= datetime.fromisoformat(raw["finished_at"])
        and annotations["summary"] == "Online Boutique 的页面变慢了"
        and percentage is not None
        and 5 <= float(percentage[1]) <= 100
        and raw["prompt"] == build_prompt(raw["alerts"], raw["observed"])
        and route_prompt._single_question(raw)
    )


def _overlap(raw, trace, sample, text, note):
    # A page can also contain unrelated completions. Do not borrow the page
    # total or a match for the same number of 500s from some other batch.
    events = trace["events"]
    number = note["archive"]
    event = events[number - 1]
    ledger = []
    seen, _ = sample_match._collect(raw, events, ledger=ledger)
    (shown,) = [rows for _, call, _, rows in ledger if call == number]
    counts = dict.fromkeys(("matched", "absent", "changed", "unknown"), 0)
    lines = text.splitlines()
    ids = set()
    for position in note["completion_lines"]:
        ((req, item),) = request_sample.page_completions(raw, event, lines[position - 1])
        if req in ids or not item or item.status != 500 or (req, item) not in shown:
            return None
        ids.add(req)
        target, consistent, _ = seen[req]
        if consistent != item or target != event["target"]:
            return None
        counts[sample.classify(req, item, raw["observed"]["requests"])] += 1
    return counts


def inspect(raw, trace, sample, view, build_prompt):
    """Only a live sample can resolve membership. Never modify the complaint or authorize an edit."""
    try:
        if (
            not isinstance(sample, sample_match.Sample)
            or not view
            or "reason" in view
            or "saved" in view
            or trace["state"] not in ("review", "no_flags")
            or raw.get("record_only")
            or raw.get("error")
            or raw.get("tool_calls_provided") is not True
            or any(k in raw for k in ("result", "messages", "before", "route_counts", "route_count_mode"))
            or grading_feedback.FIELDS.intersection(raw)
            or not holmes_io.supported_tool_prompt(raw)
            or not holmes_io.replay_counts_match(raw, trace["turns"])
        ):
            return None
        report = trajectory.parse_report(raw)
        if not report or not holmes_io._same_json(report, raw["answer"]):
            return None
        if not any(
            isinstance(item.get("explains"), str) and symptom_scope.ZERO.search(item["explains"])
            for item in report["root_causes"]
        ):
            return None
        obs = raw["observed"]
        if (
            not observation_stats.current(obs, traffic_scope.SINCE)
            or not remediate.reliable_observation(obs)
            or not sample.matches(obs)
            or not sample_match._measurement(raw)
            or view["record_digest"] != reviewer.digest(raw)
            or not checkout_cross.valid(view["matrix"], obs)
            or not _single_slow(raw, build_prompt)
        ):
            return None
        messages = holmes_io.history(raw)
        if not messages or messages[-1].get("content") != raw["analysis"]:
            return None
        decision = decision_review.review(messages)
        if decision["state"] != "answer" or decision["turn"] != trace["turns"]:
            return None
        current = decision_review._unsigned_message(messages[-1])
        stats = population_ranks.checked_counts(raw)
        check = decision_scope._match(messages[:-1], current, stats)
        if not check or check["turn"] != trace["turns"]:
            return None
        bind = incident_payment._log_binder(raw, messages, trace, check["turn"])
        if not bind:
            return None
        ref = bind(check["source"])
        # The report can qualify a claim in prose, name a different batch,
        # withdraw the conclusion, or quote incompatible denominators.
        evidence = {
            "kind": ref["kind"],
            "method": "POST" if ref["kind"] == "card_rejection" else "GET",
            "path": ref["path"],
            "claim": check["field"],
            "failed": {"count": ref["count"]},
        }
        if not latency_claim.identify(raw, evidence):
            return None
        # Two polls can have identical aggregate statistics but different IDs.
        # Check that the published overlap also comes from this live sample.
        if not holmes_io._same_json(view, sample_match.diagnose(raw, sample)):
            return None
        note, text = incident_latency._location(messages, check, ref)
        if (
            note
            and (counts := _overlap(raw, trace, sample, text, note))
            and sum(counts.values()) == ref["count"]
            and counts["matched"] <= stats["http_5xx"]
        ):
            return {**note, "poll": counts}
    except dispatch_review._INVALID:
        return None
    return None


def markdown(note):
    if not note:
        return ""
    totals = note["poll"]
    return (
        incident_latency.markdown(note)
        + "\n\n"
        + (
            "请在主报告末尾的“Agent 的完整回答”中核对原话。"
            f"事后逐笔核对上述 {sum(totals.values())} 笔失败与接收器现场样本，"
            f"有 {totals['matched']} 笔一致，{totals['absent']} 笔未收录，"
            f"{totals['changed']} 笔同号但内容不同，{totals['unknown']} 笔无法核对。"
            "仅核对完成记录，未收录不能证明发生在窗口外。告警统计和现场采样的时段可能不同。"
        )
    )
