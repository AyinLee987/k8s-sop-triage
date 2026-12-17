"""Separate an unavailable worker executable from failure of the selected Python module."""

from __future__ import annotations

import re

from triage import previous_log
from triage.agents import sop_steps
from triage.schema import Diagnosis

_EXEC = re.compile(r"python[23](?:\.[0-9]{1,2})?")
_MODULE = re.compile(r"app\.[a-z_][a-z0-9_]{0,47}")
_CONFLICT = re.compile(
    r"\b(?:started|running|committed|acked|claimed|ready|traceback|exception|\w*error|failed)\b"
    r"|no module named|not found|startup complete",
    re.IGNORECASE | re.ASCII,
)


def _one(doc):
    containers = doc.get("containers")
    if not isinstance(containers, list) or len(containers) != 1 or not isinstance(containers[0], dict):
        return None
    return containers[0] if containers[0].get("name") == "worker" else None


def _evidence(status, command, ev, pod_name):
    if (
        not isinstance(command, list)
        or len(command) != 3
        or any(not isinstance(token, str) for token in command)
        or command[1] != "-m"
        or not _MODULE.fullmatch(command[2])
        or command == sop_steps.WORKER_COMMAND
        or type(status.get("restarts")) is not int
    ):
        return None
    exe, _, module = command
    waiting = status.get("waiting_reason")
    if waiting in ("RunContainerError", "StartError", "CreateContainerError"):
        if (
            not _EXEC.fullmatch(exe)
            or module != "app.worker"
            or status["restarts"] != 0
            or "last_terminated_reason" in status
            or "last_exit_code" in status
            or ev.get("log_gap")
            or not previous_log.matched(ev.get("previous_logs"), pod_name)
        ):
            return None
        expected = f'exec: "{exe}": executable file not found in $PATH'
        if status.get("waiting_message") in (expected, "failed to create containerd task: " + expected):
            return expected
    if (
        waiting == "CrashLoopBackOff"
        and status["restarts"] > 0
        and status.get("last_terminated_reason") == "Error"
        and type(status.get("last_exit_code")) is int
        and status["last_exit_code"] == 1
        and exe == "python"
    ):
        previous = ev.get("previous_logs")
        if not isinstance(previous, dict):
            return None
        lines = sop_steps._log_lines(previous, pod_name, True)
        if not lines or bool(ev.get("log_gap")) != bool(previous.get("omitted_earlier_lines")):
            return None
        # A verified whole line in the preserved tail can prove a positive.
        # A launch or competing failure in the same sample defeats this inference.
        expected = f"No module named {module}"
        formats = {"python: " + expected, "/usr/local/bin/python: " + expected, "/usr/bin/python: " + expected}
        matched = False
        for line in lines:
            if line in formats:
                matched = True
            elif _CONFLICT.search(line):
                return None
        if matched:
            return expected
    return None


def evidence(ab, ev, namespace):
    """Only a specific, unambiguous worker startup failure can support this diagnosis."""
    if ab.name != "worker" or ab.kind != "Deployment" or ab.branch != "crash":
        return []
    pod, workload = ev.get("pod"), ev.get("workload")
    if (
        not isinstance(pod, dict)
        or not isinstance(workload, dict)
        or not pod.get("name")
        or pod.get("name") != ab.representative.get("name")
        or pod.get("app") != "worker"
        or pod.get("phase") not in ("Pending", "Running")
        or pod.get("ready") is not False
        or sop_steps.owner_workload(pod) != (ab.kind, ab.name)
        or "error" in workload
        or workload.get("truncated")
        or workload.get("kind") != ab.kind
        or workload.get("name") != ab.name
        or not namespace
        or workload.get("namespace") != namespace
    ):
        return []
    spec, status = _one(workload), _one(pod)
    if (
        not spec
        or not status
        or status.get("ready") is not False
        or status.get("running_since")
        or not status.get("startup_command")
        or status["startup_command"] != spec.get("command")
        or spec.get("args") not in (None, [])
        or spec.get("entrypoint_hidden")
    ):
        return []
    command = spec.get("command")
    if fact := _evidence(status, command, ev, pod["name"]):
        return ["command=" + " ".join(command), f"Pod/{pod['name']} {fact}"]
    return []


def diagnosis(proof, namespace, proposal=None):
    obj = {"kind": "Deployment", "name": "worker", "namespace": namespace}
    target = (proposal.object or {}) if proposal else {}
    if proof and (
        proposal is None
        or (
            proposal.status == "root_cause_found"
            and proposal.cause_category == "wrong_command"
            and target.get("kind") == obj["kind"]
            and target.get("name") == obj["name"]
            and target.get("namespace", namespace) == namespace
            and all(item in proposal.evidence for item in proof)
        )
    ):
        title = (
            "worker 指定的 Python 模块不存在"
            if "No module named" in proof[1]
            else "worker 指定的解释器无法启动"
        )
        return Diagnosis("root_cause_found", "wrong_command", title, obj, list(proof))
    return Diagnosis(
        "undetermined",
        "other",
        "worker 启动异常仍需核实",
        evidence=list(proof),
        unknowns=["未能同时核实 worker 启动设置、同一 Pod 的失败信息和诊断对象"],
    )


def checked(ab, proposal, proof, namespace):
    if (
        proposal.status == "root_cause_found"
        and proposal.cause_category == "wrong_command"
        and (ab.name == "worker" or (proposal.object or {}).get("name") == "worker")
    ) or (ab.name == "worker" and ab.branch == "crash" and proposal.status == "no_fault_found"):
        return diagnosis(proof, namespace, proposal)
    return None
