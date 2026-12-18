"""Evidence conditions for the worker timing branch of SOP step 5.

Treat a measured delay and a matching Deployment setting as separate facts.
Never infer a running Pod's environment from the current ConfigMap.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

from triage.agents import sop_steps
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
