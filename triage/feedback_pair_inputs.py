"""Strict inputs for a single, jointly blinded comparison of two tool-coach policies."""

import re
from typing import NamedTuple

from triage import (
    coach_experiment,
    coach_feedback,
    grading_feedback,
    log_assertions,
    log_precision,
    observation_stats,
    prompt_frame,
    route_prompt,
    route_snapshot,
    traffic_scope,
)
from triage.grading import digest, question

ORDER = (grading_feedback.NONE, *coach_feedback.MODES)


class Pair(NamedTuple):
    sid: str
    condition: str
    left: str
    right: str


def _settings(config):
    plan = config["plan"]
    for field in ("model_sha256", "skill_sha256"):
        value = plan.get(field)
        if not isinstance(value, str) or not re.fullmatch("[a-f0-9]{64}", value):
            raise ValueError("missing model or skill fingerprint")
    delays = plan.get("investigate_after_s")
    if (
        plan.get("frame") not in ("prod", "none")
        or type(plan.get("metrics")) is not bool
        or not isinstance(plan.get("skills"), str)
        or plan.get("prompt") not in ("auto", "v4")
        or type(plan.get("max_steps")) is not int
        or plan["max_steps"] < 1
        or type(plan.get("shards")) is not int
        or plan["shards"] < 1
        or not isinstance(plan.get("noise"), str)
        or plan.get("log_window_mode") not in ("upstream", log_precision.MODE)
        or ("log_assertion_mode" in plan and plan["log_assertion_mode"] != log_assertions.MODE)
        or (
            "route_count_mode" in plan
            and plan["route_count_mode"] not in (route_prompt.MODE, route_prompt.COMPACT_MODE)
        )
        or any(plan.get(k) != v for k, v in traffic_scope.revisions().items())
        or not isinstance(delays, dict)
        or delays.keys() != set(plan["ids"])
    ):
        raise ValueError("missing or unsupported V4 experiment settings")
    if plan["frame"] == "none":
        if plan.get(prompt_frame.PLAN) != dict.fromkeys(plan["ids"], "v4"):
            raise ValueError("historical frame=none is not a verified bare V4 control")
    elif prompt_frame.PLAN in plan:
        raise ValueError("unexpected bare V4 assignment")
    # Canonical JSON keeps list order and distinguishes false from 0. Include
    # future fields by default, excluding only the assigned intervention.
    common = {k: v for k, v in plan.items() if k != coach_experiment.MODE}
    return digest({"plan": common, "planned_repeats": config["planned_repeats"]})


def _condition(row, plan):
    cluster, noise = row.get("cluster"), row.get("noise")
    if (
        not isinstance(cluster, str)
        or not cluster.strip()
        or not isinstance(noise, list)
        or not all(isinstance(item, str) and item.strip() for item in noise)
        or row.get("prompt_version") != "v4"
        or row.get("frame") != plan["frame"]
        or row.get("metrics") is not plan["metrics"]
        or not row.get("dispatch")
        or "answer_sha256" not in row
    ):
        raise ValueError("missing or inconsistent V4 run settings")
    mode = plan["noise"]
    if mode == "random":
        if not noise or len(set(noise)) != len(noise):
            raise ValueError("missing or duplicate random noise")
    elif noise != ([] if mode in ("", "none") else list(filter(None, mode.split(",")))):
        raise ValueError("unexpected background noise")
    for field in ("log_window_mode", "log_assertion_mode", "route_count_mode"):
        enabled = field in plan and plan[field] != "upstream"
        if (field in row) != enabled or (enabled and row[field] != plan[field]):
            raise ValueError("experiment option differs from plan")
    if "route_count_mode" in plan:
        if type(row.get("route_counts_available")) is not bool:
            raise ValueError("missing route count availability")
    elif "route_counts_available" in row:
        raise ValueError("unexpected route counts")

    delay = plan["investigate_after_s"][row["scenario"]]
    if type(delay) not in (int, float):
        raise ValueError("invalid observation delay")
    wait = traffic_scope.investigation_delay({"app": "boutique", "investigate_after_s": delay})
    basis = traffic_scope.SINCE if wait else traffic_scope.POLL_WAIT
    if not observation_stats.current(row.get("before"), basis):
        raise ValueError("observation differs from plan")
    if row.get("route_counts_available") and not route_snapshot.eligible(row["before"]):
        raise ValueError("inconsistent route count availability")
    # The observed requests, the model's choices and hint exposure are outcomes.
    return digest([cluster, noise])


def matched(key, batches):
    """Require an exact join. Never silently trim an arm to the other arm's jobs."""
    groups = grading_feedback.groups(key)
    if (
        len(groups) != 2
        or len(batches) != 2
        or not groups.keys() <= set(ORDER)
        or any("plan_sha256" not in link or "cause_decidable" not in link for link in key.values())
        or len({link["reference_sha256"] for link in key.values()}) != 1
    ):
        raise ValueError("expected two distinct, jointly blinded, plan-bound coach policies")
    left, right = sorted(groups, key=ORDER.index)
    slots, settings, dispatches = {}, set(), set()
    for mode, group in groups.items():
        tags = {link["tag"] for link in group.values()}
        if len(tags) != 1:
            raise ValueError("expected one batch per policy")
        batch = batches[tags.pop()]
        if batch.config is None or batch.rows.keys() != group.keys():
            raise ValueError("incomplete policy batch")
        settings.add(_settings(batch.config))
        arm = slots[mode] = {}
        for code, row in batch.rows.items():
            condition = _condition(row, batch.config["plan"])
            job = (question(code), row["repeat"])
            ticket = row["dispatch"]
            if (
                not isinstance(ticket, str)
                or not ticket.strip()
                or ticket in dispatches
                or job in arm
                or batch.config["tickets"].get(ticket) != [*job, row["cluster"]]
            ):
                raise ValueError("ambiguous experiment dispatch")
            dispatches.add(ticket)
            arm[job] = code, condition
    if len(settings) != 1 or slots[left].keys() != slots[right].keys():
        raise ValueError("mismatched settings or experiment slots")
    pairs = []
    for job, (a, condition) in sorted(slots[left].items()):
        b, other = slots[right][job]
        if condition != other:
            raise ValueError("different cluster or noise in the same slot")
        pairs.append(Pair(job[0], condition, a, b))
    return left, right, pairs
