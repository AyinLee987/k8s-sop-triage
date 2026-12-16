"""Bind the model-visible Boutique measurement to its V4 plan, indexed summary and original answer."""

from __future__ import annotations

from triage import (
    observation_stats,
    prompt_frame,
    remediate,
    route_prompt,
    route_snapshot,
    symptom_scope,
    traffic_scope,
)
from triage.grading import digest


def matches_monitor(data: dict, basis: str) -> bool:
    """Bind a new or newly adopted result to the actual pilot input, before grading it."""
    stats = data.get("before")
    version = data.get("prompt_version")
    prompt = data.get("prompt")
    if (
        not observation_stats.current(stats, basis)
        or version not in ("v2", "v3", "v4")
        or not isinstance(prompt, str)
        or prompt.count(symptom_scope.MARKER) != 1
    ):
        return False
    line = symptom_scope.MARKER + remediate.describe(stats, checkout=version != "v2")
    if line not in prompt.splitlines():
        return False
    for lines in symptom_scope.initial_inputs(data):
        if [s for s in lines if symptom_scope.MARKER in s] != [line]:
            return False
    return True


def _basis(plan, row):
    delays = plan.get("investigate_after_s")
    if (
        any(plan.get(k) != v for k, v in traffic_scope.revisions().items())
        or plan.get("prompt") not in ("auto", "v4")
        or row.get("prompt_version") != "v4"
        or plan.get("frame") not in ("prod", "none")
        or row.get("frame") != plan["frame"]
        or type(plan.get("metrics")) is not bool
        or row.get("metrics") is not plan["metrics"]
        or not isinstance(delays, dict)
        or delays.keys() != set(plan["ids"])
        or type(delays.get(row["scenario"])) not in (float, int)
    ):
        raise ValueError("missing or inconsistent V4 monitor plan")
    wait = traffic_scope.investigation_delay(
        {"app": "boutique", "investigate_after_s": delays[row["scenario"]]}
    )
    return traffic_scope.SINCE if wait else traffic_scope.POLL_WAIT


def fingerprint(row, plan):
    """Recomputable using the sealed index. Never reopen an answer at comparison time."""
    basis = _basis(plan, row)
    stats = row.get("before")
    if not observation_stats.current(stats, basis) or not row.get("dispatch") or not row.get("answer_sha256"):
        raise ValueError("missing or inconsistent V4 monitor receipt")
    if "route_count_mode" in plan:
        mode = plan["route_count_mode"]
        available = row.get("route_counts_available")
        if (
            mode not in (route_prompt.MODE, route_prompt.COMPACT_MODE)
            or row.get("route_count_mode") != mode
            or "route_counts" in row
            or type(available) is not bool
            or (available and not route_snapshot.eligible(stats))
        ):
            raise ValueError("inconsistent route availability")
    elif route_prompt.marked(row):
        raise ValueError("unplanned route counts")
    return digest(
        {
            "version": 1,
            "answer_sha256": row["answer_sha256"],
            "before": stats,
            "route_count_mode": plan.get("route_count_mode"),
            "route_counts_available": row.get("route_counts_available"),
        }
    )


def check_answer(data, row, plan):
    """Verify the submitted question and its first echo, including explicit monitoring failures."""
    if (
        any(data.get(k) != row.get(k) for k in ("frame", "prompt_version"))
        or data.get("metrics") is not row.get("metrics")
        or digest(data.get("before")) != digest(row.get("before"))
        or not matches_monitor(data, _basis(plan, row))
        or not prompt_frame.leads_question(data, data["prompt"])
    ):
        raise ValueError("answer and index disagree on the initial observation")
    if "route_count_mode" in plan:
        if (
            data.get("route_count_mode") != plan["route_count_mode"]
            or not route_prompt.valid_record(data)
            or row.get("route_counts_available") is not (data["route_counts"] is not None)
        ):
            raise ValueError("route counts differ from visible question")
    elif route_prompt.marked(data):
        raise ValueError("unexpected route section in question")
    return fingerprint(row, plan)
