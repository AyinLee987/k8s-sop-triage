"""Evidence conditions for the worker timing branch of SOP step 5.

Treat a measured delay and a matching Deployment setting as separate facts.
Never infer a running Pod's environment from the current ConfigMap.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

from triage.agents import sop_steps
from triage.agents.base import AgentResult
from triage.schema import Diagnosis

_REF = "Deployment/worker"
_DELAY = "PROCESSING_DELAY_MS"
_CPU = re.compile(r"(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)m?")


@dataclass(frozen=True)
class _Setting:
    category: str
    label: str
    summary: str


def _setting(workload, namespace, minimum):
    if (
        not isinstance(workload, dict)
        or "error" in workload
        or workload.get("truncated")
        or type(minimum) is not int
        or minimum < 0
        or not namespace
        or workload.get("namespace") != namespace
        or workload.get("name") != "worker"
        or workload.get("kind") != "Deployment"
    ):
        return None
    desired = workload.get("desired")
    if (
        type(desired) is not int
        or desired < 1
        or any(
            type(workload.get(k)) is not int or workload[k] != desired
            for k in ("available", "ready", "updated")
        )
    ):
        return None
    containers = workload.get("containers")
    if not isinstance(containers, list) or len(containers) != 1 or not isinstance(containers[0], dict):
        return None
    worker = containers[0]
    if (
        worker.get("name") != "worker"
        or worker.get("command") != sop_steps.WORKER_COMMAND
        or worker.get("args") not in (None, [])
        or worker.get("entrypoint_hidden")
    ):
        return None
    env = worker.get("env", [])
    resources = worker.get("resources")
    if (
        not isinstance(env, list)
        or not all(isinstance(v, str) for v in env)
        or not isinstance(resources, dict)
        or not isinstance(resources.get("limits"), dict)
    ):
        return None
    cpu = resources["limits"].get("cpu")
    if not isinstance(cpu, str) or len(cpu) > 20 or not _CPU.fullmatch(cpu):
        return None
    millis = Decimal(cpu[:-1]) if cpu.endswith("m") else Decimal(cpu) * 1000
    if millis <= 0:
        return None
    low = millis <= sop_steps.CPU_BASELINE_M["worker"] // 10
    entries = [v for v in env if v.startswith((_DELAY + "=", _DELAY + " <-"))]
    delay = None
    if entries:
        if len(entries) != 1 or not re.fullmatch(_DELAY + r"=(?:0|[1-9][0-9]{0,4})", entries[0]):
            return None
        delay = int(entries[0].split("=")[1])
        # The worker sleeps for at least this duration before completing the
        # commit. A shorter sample conflicts with this configuration.
        if delay > 10000 or delay > minimum:
            return None
    if delay is not None and delay >= sop_steps.SLOW_MS:
        if low:
            return None  # two abnormal settings, no unique attribution
        return _Setting("processing_too_slow", entries[0], "worker 的处理延迟配置偏高")
    if low:
        return _Setting("cpu_limit_too_low", f"limits.cpu={cpu}", "worker 的 CPU limit 显著低于基线")
    return None


def assess(app, workload, namespace):
    """Use only facts collected for the current slow worker branch."""
    rows = app["slow_lines"][_REF]
    observation = rows[-1]
    check = app.get("worker_delay_check")
    if check is not None:
        pod, _, line = observation.partition("] ")
        event = sop_steps._worker_event(line)
        if not event.slow or event.elapsed_ms is None:
            return unresolved("worker 提交耗时待核实")
        observation = f"{pod}] committed, elapsed_ms >= {int(event.elapsed_ms)}"
        if "gap" in check:
            return Diagnosis(
                "undetermined",
                "other",
                "worker 提交耗时待核实",
                evidence=[observation],
                unknowns=[check["gap"]],
            )
    elif len(observation) > 300:
        pod, _, line = observation.partition("] ")
        event = sop_steps._worker_event(line)
        observation = (
            f"{pod}] committed, elapsed_ms >= {sop_steps.SLOW_MS}" if event.slow else "worker 提交耗时异常"
        )
    setting = _setting(workload, namespace, app["worker_min_ms"])
    if not setting:
        return unresolved(observation)
    if check is not None and (
        workload.get("desired") != check["replicas"] or setting.label != f"{_DELAY}={check['delay_ms']}"
    ):
        return unresolved(observation)
    return Diagnosis(
        "root_cause_found",
        setting.category,
        setting.summary,
        {"kind": "Deployment", "name": "worker", "namespace": namespace},
        [observation, setting.label],
    )


def unresolved(observation):
    return Diagnosis(
        "undetermined",
        "other",
        "worker 提交耗时异常",
        evidence=[observation],
        unknowns=["未能从同一工作负载的配置和提交耗时核实单一原因"],
    )


def checked(proposal, supported):
    """Veto only a direct decision. Never turn a model abstention into a positive."""
    if proposal.status not in ("root_cause_found", "no_fault_found"):
        return proposal
    if supported.status == "undetermined":
        return supported
    obj = proposal.object or {}
    if (
        proposal.status == supported.status == "root_cause_found"
        and proposal.cause_category == supported.cause_category
        and obj.get("kind") == "Deployment"
        and obj.get("name") == "worker"
        and obj.get("namespace", supported.object["namespace"]) == supported.object["namespace"]
        and supported.evidence[1] in proposal.evidence
    ):
        return proposal
    return unresolved(supported.evidence[0])


class LogWindows:
    """Validate new, larger current-log windows against the exact lines retained during sampling."""

    def __init__(self, app, namespace):
        self.namespace = namespace
        self.delay = app["worker_delay_check"].get("delay_ms")
        sample = app["logs"][_REF]
        self.rows = {}
        self.verified = set()
        for name in sample["pods"]:
            prefix = f"[{name}] "
            self.rows[name] = [line[len(prefix) :] for line in sample["lines"] if line.startswith(prefix)]

    def observe(self, args, reply):
        if not isinstance(args, dict) or not isinstance(reply, dict) or "note" in reply:
            return
        name = args.get("pod")
        tail = args.get("tail", 60)
        if (
            not self.delay
            or "container" in args
            or "container" in reply
            or not isinstance(name, str)
            or not self.rows.get(name)
            or (args.get("namespace") or self.namespace) != self.namespace
            or args.get("previous", False) is not False
            or type(tail) is not int
            or tail <= 60
            or "omitted_earlier_lines" in reply
        ):
            return
        tail = min(200, tail)
        lines = sop_steps._log_lines(reply, name, False)
        prior = self.rows[name]
        if not lines or len(lines) > tail or lines[-len(prior) :] != prior:
            return
        for line in lines[: -len(prior)]:
            event = sop_steps._worker_event(line)
            if (
                event.timing_gap
                or not (event.consuming or event.started)
                or (event.elapsed_ms is not None and event.elapsed_ms < self.delay)
                or sop_steps.has_dependency_error(line)
                or sop_steps.ERROR_PATTERN.search(line)
            ):
                return
        self.rows[name] = list(lines)
        self.verified.add((name, tail))


def _new_worker_read(events, namespace, windows):
    """A cached, rejected or unrelated tool call cannot supersede the sampled worker evidence."""
    for event in events:
        if event.get("type") != "tool" or event.get("duplicate"):
            continue
        args = event.get("args", {})
        if args.get("namespace") != namespace:
            continue
        tool = event.get("name")
        if tool == "get_logs" and str(args.get("pod")).startswith("worker-"):
            if (
                not event.get("ok")
                or "container" in args
                or args.get("previous") is not False
                or not windows
                or (args["pod"], args.get("tail")) not in windows.verified
            ):
                return True
            continue
        if not event.get("ok"):
            continue
        if (
            tool == "overview"
            or (tool == "get_workload" and args.get("name") == "worker")
            or (tool == "get_configmap" and args.get("name") == "app-config")
            or (tool == "get_pod" and str(args.get("name")).startswith("worker-"))
        ):
            return True
    return False


def after_free(result, tools, app, since, *, supported=None, windows=None):
    """Carry the four-replica review across a handoff, without converting an abstention into a claim."""
    review = app.get("worker_delay_check")
    if review is None or "free_investigation" not in result.notes:
        return result
    proposed = result.diagnosis
    if proposed.status != "no_fault_found" and not (
        proposed.status == "root_cause_found"
        and proposed.cause_category in ("processing_too_slow", "cpu_limit_too_low")
    ):
        return result
    if _new_worker_read(tools.trace.events[since:], tools.namespace, windows):
        verdict = Diagnosis(
            "undetermined",
            "other",
            "worker 提交耗时待复核",
            unknowns=["自由排查中的 worker 查询尚未与各副本原有日志和延迟设置核对一致"],
        )
    elif supported is None:
        verdict = Diagnosis(
            "undetermined",
            "other",
            "worker 提交耗时待核实",
            unknowns=[review.get("gap", "未能核实配置和提交耗时")],
        )
    else:
        verdict = checked(proposed, supported)
        if verdict.status == "root_cause_found":
            verdict = supported
    tools.trace.add(type="sop_step", name="worker_delay_review", phase="free", status=verdict.status)
    return AgentResult(verdict, result.stop_reason, [*result.notes, "worker_delay_review"])
