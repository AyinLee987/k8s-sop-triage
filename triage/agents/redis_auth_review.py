"""Refuse an unqualified all-clear after observing an explicit Redis authentication failure."""

from __future__ import annotations

from triage import holmes_io, redis_events
from triage.agents import sop_steps
from triage.agents.base import AgentResult
from triage.schema import Diagnosis

_CLIENT = {"Deployment/api": "redis_unavailable", "Deployment/worker": "redis_retry"}
_NOTES = {
    "api": "API 当前容器日志记录 Redis 认证失败",
    "worker": "worker 当前容器日志记录 Redis 认证失败",
    "probe": "未就绪的 Redis Pod 出现就绪探针认证失败",
}


def _failure(line, expected):
    # No substring matching against user text, an exception detail or a quoted JSON record.
    if not isinstance(line, str) or len(line) > 8192:
        return False
    try:
        sample = holmes_io.parse_object(line)
    except (ValueError, RecursionError, OverflowError):
        return False
    return (
        holmes_io._same_json(sample, sample)
        and sample.get("event", sample.get("phase")) == expected
        and sample.get("phase", expected) == expected
        and sample.get("error_type") == "AuthenticationError"
    )


def branch(ab, evidence, namespace):
    workload = evidence.get("workload") or {}
    pod = ab.representative
    if (
        ab.branch != "not_ready"
        or not pod
        or pod.get("ready") is not False
        or not namespace
        or workload.get("namespace") != namespace
        or "error" in workload
        or workload.get("truncated")
        or (workload.get("kind"), workload.get("name")) != (ab.kind, ab.name)
        or sop_steps.owner_workload(pod) != (ab.kind, ab.name)
    ):
        return None
    if (ab.kind, ab.name) == ("StatefulSet", "redis"):
        events = redis_events.select(evidence.get("events"), [pod], workload, namespace)
        if any(redis_events.readiness_auth(row) for row in events.get("events", [])):
            return "probe"
        return None
    expected = _CLIENT.get(f"{ab.kind}/{ab.name}")
    if not expected or not pod.get("name") or evidence.get("previous_logs") is not None:
        return None
    lines = sop_steps._log_lines(evidence.get("logs"), pod["name"], False)
    return ab.name if any(_failure(line, expected) for line in lines or ()) else None


def application(app, ref):
    expected = _CLIENT.get(ref)
    if not expected:
        return None
    names = (app["logs"].get(ref) or {}).get("pods", [])
    for line in app["dependency_lines"].get(ref, []):
        start, sep, raw = line.partition("] ")
        if sep and start.startswith("[") and start[1:] in names and _failure(raw, expected):
            return ref.split("/")[1]
    return None


def check(result, signal, tools):
    if signal is None or result.diagnosis.status != "no_fault_found":
        return result
    phase = "free" if "free_investigation" in result.notes else "branch"
    tools.trace.add(type="sop_step", name="redis_auth_review", source=signal, phase=phase)
    diagnosis = Diagnosis(
        "undetermined",
        "other",
        "无故障结论与本次排查中的 Redis 认证错误冲突",
        evidence=[_NOTES[signal]],
        unknowns=["请核对受影响实例的认证状态和恢复时间，现有错误不能单独定位密码来源"],
    )
    return AgentResult(diagnosis, result.stop_reason, [*result.notes, "redis_auth_review:" + signal])
