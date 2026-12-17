"""Validate a running worker's configured entrypoint before blaming it for a stalled queue."""

from __future__ import annotations

from triage.agents import config_drift
from triage.schema import Diagnosis

BASELINE = ["python", "-m", "app.worker"]
WEB = (
    ["python", "-m", "uvicorn", "app.api:app", "--host", "0.0.0.0", "--port", "8000"],
    ["uvicorn", "application"],
)
_REF = "Deployment/worker"


def _unknown(reason):
    return {"state": "unknown", "reason": reason}


def inspect(workload, overview, app, owner):
    """A deployment template does not prove the current process of every replica."""
    rows = [x for x in overview["workloads"] if (x["kind"], x["name"]) == ("Deployment", "worker")]
    if (
        len(rows) != 1
        or not isinstance(workload, dict)
        or "error" in workload
        or workload.get("truncated")
        or workload.get("kind") != "Deployment"
        or workload.get("name") != "worker"
        or not overview.get("namespace")
        or workload.get("namespace") != overview["namespace"]
    ):
        return _unknown("未核实同一命名空间的 Deployment/worker")
    specs = workload.get("containers")
    if (
        not isinstance(specs, list)
        or len(specs) != 1
        or not isinstance(specs[0], dict)
        or specs[0].get("name") != "worker"
    ):
        return _unknown("未核实唯一的 worker 容器")
    worker = specs[0]
    command = worker.get("command")
    if worker.get("args") not in (None, []) or worker.get("entrypoint_hidden"):
        return _unknown("worker 的启动命令或附加参数未核实")
    if command == BASELINE:
        return {"state": "baseline", "command": command}
    if command not in WEB:
        return _unknown("worker 的程序入口不明，不能据此断言未启动消费者")
    pods = [p for p in overview["pods"] if owner(p) == ("Deployment", "worker")]
    if (
        not config_drift._settled(rows[0], len(pods))
        or not config_drift._settled(workload, len(pods))
        or any(not _ready(p) for p in pods)
    ):
        return _unknown("worker 正在切换副本或容器状态无法核实")
    samples = app.get("logs", {}).get(_REF, {})
    names = [p["name"] for p in pods]
    if (
        len(set(names)) != len(names)
        or samples.get("pods") != names
        or not samples.get("lines")
        or any(gap.startswith(_REF + " ") for gap in app.get("log_gaps", ()))
    ):
        return _unknown("worker 各副本的当前日志不完整，无法核对消费活动")
    if app.get("worker_consuming") is not False:
        return _unknown("worker 有消费活动或无法核实，不能仅凭部署模板判断未启动消费者")
    return {"state": "web", "command": command, "citation": "command=" + " ".join(command), "pods": len(names)}


def _ready(pod):
    containers = pod.get("containers")
    return (
        isinstance(pod.get("name"), str)
        and bool(pod["name"])
        and pod.get("app") == "worker"
        and pod.get("ready") is True
        and pod.get("phase") == "Running"
        and isinstance(containers, list)
        and len(containers) == 1
        and isinstance(containers[0], dict)
        and containers[0].get("name") == "worker"
        and containers[0].get("ready") is True
    )


def diagnosis(entry, namespace, proposal=None):
    """Only exact configuration evidence is admitted. Never echo an unknown command."""
    if entry["state"] == "web":
        obj = {"kind": "Deployment", "name": "worker", "namespace": namespace}
        target = (proposal.object or {}) if proposal else {}
        if proposal is None or (
            target.get("kind") == obj["kind"]
            and target.get("name") == obj["name"]
            and target.get("namespace", namespace) == namespace
            and entry["citation"] in proposal.evidence
        ):
            return Diagnosis(
                "root_cause_found",
                "wrong_command",
                "worker 部署配置运行 Uvicorn，偏离消费者入口",
                obj,
                [entry["citation"], f"核对了 {entry['pods']} 个 worker 副本的当前日志，抽样未见消费活动"],
            )
    return Diagnosis(
        "undetermined",
        "other",
        "worker 启动命令归因待核实",
        unknowns=[entry.get("reason", "启动命令、对象或引文与当前证据不符")],
    )
