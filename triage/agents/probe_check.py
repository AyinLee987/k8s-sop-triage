"""Check a specific API HTTP probe against the abnormal Pod, its event and its Deployment."""

from __future__ import annotations

import re

from triage import pod_events
from triage.agents import sop_steps
from triage.schema import Diagnosis

_CATEGORY = "probe_misconfigured"


def evidence(ab, ev: dict, namespace: str) -> list[str]:
    """Check the API's HTTP probe against the same Pod event and the lab SOP."""
    if ab.name != "api" or ab.kind != "Deployment" or ab.branch not in ("crash", "not_ready"):
        return []
    workload, pod = ev.get("workload") or {}, ev.get("pod") or {}
    if (
        not isinstance(workload, dict)
        or not isinstance(pod, dict)
        or "error" in workload
        or workload.get("truncated")
        or pod != ab.representative
        or not pod.get("name")
    ):
        return []
    specs, observed = workload.get("containers") or [], pod.get("containers") or []
    if (
        workload.get("name") != ab.name
        or workload.get("namespace") != namespace
        or workload.get("kind") != ab.kind
        or sop_steps.owner_workload(pod) != (ab.kind, ab.name)
        or type(specs) is not list
        or type(observed) is not list
        or len(specs) != 1
        or len(observed) != 1
        or not isinstance(specs[0], dict)
        or not isinstance(observed[0], dict)
        or specs[0].get("name") != "api"
        or observed[0].get("name") != "api"
    ):
        return []
    live = ab.branch == "crash"
    if live:
        restarts = observed[0].get("restarts")
        if (
            type(restarts) is not int
            or restarts <= 0
            or observed[0].get("last_terminated_reason") == "OOMKilled"
        ):
            return []
    else:
        lines = (ev.get("logs") or {}).get("lines")
        if ev.get("log_gap") or not lines or sop_steps.has_dependency_error("\n".join(lines)):
            return []
    key, marker = ("livenessProbe", "Liveness") if live else ("readinessProbe", "Readiness")
    spec = specs[0]
    probe = spec.get(key)
    if (
        not isinstance(probe, dict)
        or not isinstance(probe.get("httpGet"), dict)
        or any(key in probe for key in ("tcpSocket", "grpc", "exec"))
    ):
        return []
    http = probe["httpGet"]
    path, port = http.get("path"), http.get("port")
    if (
        not isinstance(path, str)
        or not path.startswith("/")
        or http.get("host")
        or http.get("httpHeaders")
        or http.get("httpHeaderCount")
        or http.get("scheme", "HTTP") != "HTTP"
    ):
        return []
    wrong_path = path != ("/health/live" if live else "/health/ready")
    available = spec.get("ports")
    if not isinstance(available, list) or not all(isinstance(p, dict) for p in available):
        return []
    ports = [p.get("containerPort") for p in available if p.get("name") == "http"]
    if len(ports) != 1 or type(ports[0]) is not int or not 1 <= ports[0] <= 65535:
        return []
    actual = pod.get("probe_targets")
    if not isinstance(actual, dict) or actual.get(key) != {"path": path, "port": port, "http_port": ports[0]}:
        return []
    wrong_port = type(port) is int and 0 < port <= 65535 and port != ports[0]
    receipt = ev.get("events")
    if (
        not isinstance(receipt, dict)
        or "error" in receipt
        or receipt.get("truncated")
        or receipt.get("namespace") != namespace
        or not isinstance(receipt.get("events"), list)
    ):
        return []
    events = [
        row
        for row in receipt["events"]
        if isinstance(row, dict) and isinstance(row.get("message"), str) and pod_events.api_event(pod, row)
    ]
    owner = f"Pod/{pod['name']}"
    killed = any(
        e.get("object") == owner
        and e.get("reason") == "Killing"
        and e.get("type") == "Normal"
        and e.get("message", "").startswith("Container api failed liveness probe,")
        for e in events
    )
    for event in events:
        if event.get("object") != owner or event.get("type") != "Warning" or event.get("reason") != "Unhealthy":
            continue
        line = event.get("message", "")
        prefix = f"{marker} probe failed: "
        if not line.startswith(prefix):
            continue
        detail = line[len(prefix) :]
        expected_port = port == "http" or (type(port) is int and port == ports[0])
        missing_path = wrong_path and expected_port and detail == "HTTP probe failed with statuscode: 404"
        refused = wrong_port and re.search(rf"\bdial tcp [^\s]+:{port}: connect: connection refused\Z", detail)
        # A 503 can be caused by a dependency. Only a liveness check
        # pointing at readiness, with a matching restart, supports this case.
        crossed = (
            live
            and killed
            and path == "/health/ready"
            and expected_port
            and detail == "HTTP probe failed with statuscode: 503"
        )
        if missing_path or refused or crossed:
            proof = [f"{owner} {line[:250]}", f"{key} path={path}, port={port}"]
            if crossed:
                proof.append(f"{owner} Killing: failed liveness probe")
            return proof
    return []


def checked(proposal, proof, namespace, *, workload):
    """Constrain a direct J1 probe verdict. A model abstention still follows the ordinary SOP."""
    if workload != "api" and (proposal.object or {}).get("name") != "api":
        return None
    found = proposal.status == "root_cause_found" and proposal.cause_category == _CATEGORY
    if not found and not (proposal.status == "no_fault_found" and proof):
        return None
    obj = proposal.object or {}
    if (
        found
        and proof
        and obj.get("name") == "api"
        and obj.get("kind") == "Deployment"
        and obj.get("namespace", namespace) == namespace
        and all(row in proposal.evidence for row in proof)
    ):
        # The same evidence can coexist with speculative model prose. Return only
        # the verified object and the actual event/configuration pair.
        live = proof[1].startswith("livenessProbe ")
        title = "API 存活探针配置异常，Pod 出现重启" if live else "API 就绪探针配置异常，Pod 未就绪"
        return Diagnosis(
            "root_cause_found",
            _CATEGORY,
            title,
            {"kind": "Deployment", "name": "api", "namespace": namespace},
            list(proof),
        )
    gap = "未核实同一 API Pod 的探针事件、配置和异常状态"
    if proof:
        gap = "探针异常与无故障判断冲突" if not found else "诊断对象或引用的探针证据与本次核对不一致"
    return Diagnosis("undetermined", "other", "探针诊断待核实", evidence=list(proof), unknowns=[gap])
