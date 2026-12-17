"""Refuse an unqualified all-clear after observing an explicit Redis authentication failure."""

from __future__ import annotations

from triage import holmes_io, redis_events
from triage.agents import sop_steps
from triage.agents.base import AgentResult
from triage.log_time import timestamp_ns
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
        return (
            holmes_io._same_json(sample, sample)
            and sample.get("event", sample.get("phase")) == expected
            and sample.get("phase", expected) == expected
            and sample.get("error_type") == "AuthenticationError"
        )
    except (ValueError, RecursionError, OverflowError):
        return False


def _current(pod, app, *, event=None):
    containers = pod.get("containers")
    if (
        pod.get("app") != app
        or pod.get("phase") != "Running"
        or not isinstance(containers, list)
        or len(containers) != 1
        or containers[0].get("name") != app
        or containers[0].get("waiting_reason")
        or type(containers[0].get("ready")) is not bool
        or pod.get("ready") is not containers[0]["ready"]
        or type(containers[0].get("restarts")) is not int
        or containers[0]["restarts"] < 0
    ):
        return False
    container = containers[0]
    if "running_since" not in container:
        return container["restarts"] == 0
    started = timestamp_ns(container["running_since"])
    created = timestamp_ns(pod.get("created"))
    if started is None or created is None or started < created:
        return False
    return event is None or started <= timestamp_ns(event.get("time"))


def client(pods, name, app):
    candidates = [p for p in pods if p.get("name") == name]
    if len(candidates) != 1:
        return False
    pod = candidates[0]
    return (
        sop_steps.owner_workload(pod) == ("Deployment", app)
        and isinstance(name, str)
        and name.startswith(pod["owner"].split("/", 1)[1] + "-")
        and _current(pod, app)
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
        return dependency({"events": evidence.get("events"), "pods": ab.pods, "workload": workload}, namespace)
    expected = _CLIENT.get(f"{ab.kind}/{ab.name}")
    if (
        not expected
        or not client(ab.pods, pod.get("name"), ab.name)
        or evidence.get("previous_logs") is not None
    ):
        return None
    lines = sop_steps._log_lines(evidence.get("logs"), pod["name"], False)
    return ab.name if any(_failure(line, expected) for line in lines or ()) else None


def dependency(view, namespace):
    """Redis may be the secondary workload or be classified by a restart first."""
    if not view:
        return None
    pods = view["pods"]
    events = redis_events.select(view["events"], pods, view["workload"], namespace)
    unready = {
        "Pod/" + p["name"]: p for p in pods if isinstance(p.get("name"), str) and p.get("ready") is False
    }
    for row in events.get("events", []):
        pod = unready.get(row["object"])
        if pod and redis_events.readiness_auth(row) and _current(pod, "redis", event=row):
            return "probe"
    return None


def affected(app, overview):
    # Review the bounded, validated current-container samples, not just the
    # first client selected or the last 15 error lines rendered to the model.
    for ref, expected in _CLIENT.items():
        sample = app["logs"].get(ref) or {}
        names = sample.get("pods", [])
        for line in sample.get("lines", []):
            start, sep, raw = line.partition("] ")
            if sep and start.startswith("[") and start[1:] in names and _failure(raw, expected):
                workload = ref.split("/")[1]
                if client(overview["pods"], start[1:], workload):
                    yield workload, start[1:]


def application(app, overview):
    return next((workload for workload, _ in affected(app, overview)), None)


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
