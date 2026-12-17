"""Refuse an unqualified all-clear after observing an explicit Redis authentication failure."""

from __future__ import annotations

from triage import holmes_io, redis_events, redis_source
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


def source_check(proposal, namespace, overview, names):
    """A rotation attribution needs more than the template when the affected pod refers elsewhere."""
    target = proposal.object or {}
    if (
        not names
        or proposal.status != "root_cause_found"
        or proposal.cause_category != "dependency_auth_failed"
        or target.get("kind") != "Secret"
        or target.get("name") != "redis-auth"
        or not namespace
        or target.get("namespace", namespace) != namespace
        or overview.get("namespace") != namespace
        or overview.get("truncated")
        or "error" in overview
    ):
        return None
    citations = []
    for p in overview["pods"]:
        delta = p.get(redis_source.SOURCE_FIELD)
        if p.get("name") not in names or p.get("app") not in ("api", "worker"):
            continue
        if not client(overview["pods"], p["name"], p["app"]):
            continue
        if delta == {"template": "redis_auth", "pod": "direct"}:
            detail = "直接赋值"
        elif delta == {"template": "redis_auth", "pod": "other_reference"}:
            detail = "另一项引用"
        else:
            continue
        citations.append(
            f"Pod/{p['name']} 报 Redis 认证失败，REDIS_PASSWORD 使用{detail}，部署模板引用 redis-auth/password"
        )
    if not citations:
        return None
    return Diagnosis(
        "undetermined",
        "other",
        "报错副本的密码声明与模板不同，尚不能归因于 Secret 轮换",
        evidence=sorted(citations)[:3],
        unknowns=["核对此副本的配置来源、最近发布和其他副本同期的认证结果，未读取实际密码"],
    )


def check(result, signal, tools, *, overview, clients):
    if signal is None:
        return result
    phase = "free" if "free_investigation" in result.notes else "branch"
    if held := source_check(result.diagnosis, tools.namespace, overview, clients):
        tools.trace.add(type="sop_step", name="redis_source_review", phase=phase)
        return AgentResult(held, result.stop_reason, [*result.notes, "redis_source_review"])
    if result.diagnosis.status != "no_fault_found":
        return result
    tools.trace.add(type="sop_step", name="redis_auth_review", source=signal, phase=phase)
    diagnosis = Diagnosis(
        "undetermined",
        "other",
        "无故障结论与本次排查中的 Redis 认证错误冲突",
        evidence=[_NOTES[signal]],
        unknowns=["请核对受影响实例的认证状态和恢复时间，现有错误不能单独定位密码来源"],
    )
    return AgentResult(diagnosis, result.stop_reason, [*result.notes, "redis_auth_review:" + signal])
