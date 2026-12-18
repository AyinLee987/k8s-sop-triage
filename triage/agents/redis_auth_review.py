"""Refuse an unqualified all-clear after observing an explicit Redis authentication failure."""

from __future__ import annotations

from triage import config_privacy, redis_events, redis_source
from triage.agents import redis_peer, sop_steps
from triage.agents.base import AgentResult
from triage.schema import Diagnosis

_CLIENT = {"Deployment/api": "redis_unavailable", "Deployment/worker": "redis_retry"}
_NOTES = {
    "api": "API 当前容器日志记录 Redis 认证失败",
    "worker": "worker 当前容器日志记录 Redis 认证失败",
    "probe": "未就绪的 Redis Pod 出现就绪探针认证失败",
}


def _failure(line, expected):
    return redis_events.auth_error(line, expected) is not None


def client(pods, name, app):
    candidates = [p for p in pods if p.get("name") == name]
    if len(candidates) != 1:
        return False
    pod = candidates[0]
    return (
        sop_steps.owner_workload(pod) == ("Deployment", app)
        and isinstance(name, str)
        and name.startswith(pod["owner"].split("/", 1)[1] + "-")
        and redis_events.current_container(pod, app)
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


def _probe(view, namespace):
    if not view or not isinstance(view.get("pods"), list) or not isinstance(view.get("workload"), dict):
        return None
    events = redis_events.select(view.get("events"), view["pods"], view["workload"], namespace)
    return next((row for row in events.get("events", []) if redis_events.readiness_auth(row)), None)


def dependency(view, namespace):
    """Redis may be the secondary workload or be classified by a restart first."""
    return "probe" if _probe(view, namespace) else None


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


def _redis_template(workload, namespace):
    if (
        not isinstance(workload, dict)
        or workload.get("name") != "redis"
        or workload.get("kind") != "StatefulSet"
        or workload.get("namespace") != namespace
        or workload.get("truncated")
        or "error" in workload
    ):
        return False
    containers = workload.get("containers")
    if not isinstance(containers, list) or len(containers) != 1 or not isinstance(containers[0], dict):
        return False
    c = containers[0]
    volumes = workload.get("volumes")
    mounts = c.get("volumeMounts")
    return (
        c.get("name") == "redis"
        and not c.get("entrypoint_hidden")
        and not c.get("command")
        and c.get("args") == ["redis-server", "/etc/redis-config/redis.conf"]
        and c.get("env") == ["REDISCLI_AUTH <- secretKeyRef:redis-auth/password"]
        and not c.get("envFrom")
        and isinstance(mounts, list)
        and all(isinstance(m, str) for m in mounts)
        and sorted(mounts) == ["auth -> /etc/redis-auth", "config -> /etc/redis-config", "data -> /data"]
        and isinstance(volumes, list)
        and all(isinstance(v, str) for v in volumes)
        and sorted(volumes)
        == [
            "auth <- secret:redis-auth keys=['redis-auth.conf']",
            "config <- configMap:redis-config",
            "data <- volumeClaimTemplate",
        ]
    )


def file_basis(view, namespace):
    """Compare the visible template and ordered directives, not the password or the loaded file."""
    if not namespace or not _redis_template(view.get("workload"), namespace):
        return "template_gap"
    cm = view.get("configmap")
    if (
        not isinstance(cm, dict)
        or cm.get("name") != "redis-config"
        or cm.get("namespace") != namespace
        or cm.get("truncated")
        or "error" in cm
        or not isinstance(cm.get("clipped_keys", []), list)
        or "redis.conf" in cm.get("clipped_keys", [])
        or not isinstance(cm.get("data"), dict)
    ):
        return "file_gap"
    conf = cm["data"].get("redis.conf")
    if not isinstance(conf, str) or not conf or len(conf) > 2000:
        return "file_gap"
    lines = [line.strip(" \t") for line in conf.replace("\r\n", "\n").split("\n") if line.strip(" \t")]
    if lines == sop_steps.REDIS_BASELINE:
        return "baseline"
    if lines == [*sop_steps.REDIS_BASELINE, "requirepass " + config_privacy.HIDDEN]:
        return "override"
    return "different"


_FILE_GAPS = {
    "template_gap": "无法核实 StatefulSet/redis 的启动参数、卷挂载和认证引用与基线相符",
    "file_gap": "未取得同一命名空间内完整的 redis-config/redis.conf",
    "different": "redis.conf 的配置项或顺序与基线不同，需核实实际生效的认证配置",
}


def file_diagnosis(view, namespace):
    """Review step 4 and 5 evidence. Do not pass a missing baseline to the rotation branch."""
    basis = file_basis(view, namespace)
    target = {"kind": "StatefulSet", "name": "redis", "namespace": namespace}
    probe = _probe(view, namespace)
    facts = [f"{probe['object']} {probe['time']} {probe['message']}"] if probe else []
    if basis == "override":
        return Diagnosis(
            "root_cause_found",
            "dependency_config_error",
            "redis-config 在 include 之后追加了 requirepass，疑似覆盖认证设置",
            target,
            ["redis-config: requirepass " + config_privacy.HIDDEN, *facts],
        )
    if basis in _FILE_GAPS or not probe:
        reason = _FILE_GAPS.get(basis, "未核实当前 Redis 容器的就绪探针认证失败")
        return Diagnosis("undetermined", "other", "Redis 认证故障的配置依据不足", target, facts, [reason])
    return Diagnosis(
        "root_cause_found",
        "dependency_config_error",
        "Redis 就绪探针认证失败，怀疑运行时认证配置发生变化",
        target,
        [*facts, "redis-config 的 redis.conf 配置项与基线一致"],
        ["未读取密码，仍需核实实际加载的配置、客户端同期认证结果和变更记录"],
    )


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


def _file_check(proposal, namespace, view, later):
    """Scope to the quoted probe and file, not arbitrary wording in a final answer."""
    obj = proposal.object or {}
    if (
        not view
        or not namespace
        or proposal.status != "root_cause_found"
        or proposal.cause_category != "dependency_config_error"
        or obj.get("kind") != "StatefulSet"
        or obj.get("name") != "redis"
        or obj.get("namespace", namespace) != namespace
    ):
        return None
    quotes = {
        line
        for line in proposal.evidence
        if redis_events.readiness_auth({"type": "Warning", "reason": "Unhealthy", "message": line})
    }
    if not quotes:
        return None
    # A successful follow-up could have added evidence this check has not examined.
    # Cached returns are not new observations. Never assume a later receipt's contents.
    for ev in later:
        if ev.get("type") != "tool" or not ev.get("ok") or ev.get("duplicate"):
            continue
        args = ev.get("args", {})
        if args.get("namespace") != namespace:
            continue
        if ev.get("name") in ("get_events", "get_workload", "get_pod", "get_configmap", "overview"):
            return None
        if ev.get("name") == "get_logs" and str(args.get("pod", "")).startswith("redis-"):
            return None
    events = redis_events.select(view.get("events"), view["pods"], view["workload"], namespace)
    verified = {e["message"] for e in events.get("events", []) if redis_events.readiness_auth(e)}
    if not quotes <= verified:
        return Diagnosis(
            "undetermined",
            "other",
            "无法将引用的认证探针报错核实到当前 Redis 容器",
            unknowns=["请核对就绪探针原文、Pod 身份、事件时间和当前容器启动时间"],
        )
    basis = file_basis(view, namespace)
    if basis in _FILE_GAPS or (basis == "override" and "redis-config 与基线一致" in proposal.evidence):
        return file_diagnosis(view, namespace)
    return None


def check(result, signal, tools, *, overview, clients, app=None, view=None, since=0):
    phase = "free" if "free_investigation" in result.notes else "branch"
    if view and (checked := _file_check(result.diagnosis, tools.namespace, view, tools.trace.events[since:])):
        tools.trace.add(type="sop_step", name="redis_file_review", phase=phase, status=checked.status)
        return AgentResult(checked, result.stop_reason, [*result.notes, "redis_file_review"])
    if signal is None:
        return result
    if held := source_check(result.diagnosis, tools.namespace, overview, clients):
        tools.trace.add(type="sop_step", name="redis_source_review", phase=phase)
        return AgentResult(held, result.stop_reason, [*result.notes, "redis_source_review"])
    if held := redis_peer.from_samples(result.diagnosis, tools.namespace, overview, app):
        tools.trace.add(type="sop_step", name="redis_peer_review", phase=phase)
        return AgentResult(held, result.stop_reason, [*result.notes, "redis_peer_review"])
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
