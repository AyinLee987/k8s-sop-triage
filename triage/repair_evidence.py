"""Validate repair evidence before a reflection model can learn from it."""

from __future__ import annotations

from triage import remediate


def complete_fix(record: dict, sid: str) -> bool:
    """Accept either outcome of a complete independent engineer run, never a partial one."""
    if (
        not isinstance(record, dict)
        or record.get("scenario") != sid
        or any(key in record for key in ("reset_error", "restore_error", "error"))
        or not remediate.reliable_observation(record.get("before"))
        or record["before"]["resolved"]
        or not isinstance(record.get("steps"), list)
        or not record["steps"]
        or type(record.get("resolved")) is not bool
        or record.get("outcome") != ("resolved" if record["resolved"] else "not_resolved")
    ):
        return False
    initial = record["before"]
    for number, step in enumerate(record["steps"], 1):
        if (
            not isinstance(step, dict)
            or type(step.get("n")) is not int
            or step["n"] != number
            or not isinstance(step.get("operation"), str)
            or not step["operation"].strip()
            or type(step.get("improved")) is not bool
            or not remediate.reliable_observation(step.get("observation"))
            or step.get("rollout_failed")
        ):
            return False
        if any(
            initial.get(key) != step["observation"].get(key) for key in ("traffic_scope", "summary_revision")
        ):
            return False
    return record["steps"][-1]["observation"]["resolved"] is record["resolved"]
