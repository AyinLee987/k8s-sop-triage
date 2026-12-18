"""Bound an OOM diagnosis to the affected container, its current state and the lab baseline."""

from __future__ import annotations

import re

from triage.schema import Diagnosis

# Deployment defaults from tiktok-k8s-lab/k8s/{api,worker}.yaml, in MiB.
BASELINE = {"worker": 128, "api": 192}
CATEGORY = "memory_limit_too_low"


def _named(rows, name):
    if not isinstance(rows, list) or not all(isinstance(c, dict) for c in rows):
        return None
    matches = [c for c in rows if c.get("name") == name]
    return matches[0] if len(matches) == 1 else None


def _limit(container):
    resources = (container or {}).get("resources")
    limits = resources.get("limits") if isinstance(resources, dict) else None
    memory = limits.get("memory") if isinstance(limits, dict) else None
    if isinstance(memory, str) and re.fullmatch(r"[1-9][0-9]{0,8}Mi", memory):
        return memory
    return None


def _killed(state):
    death = state.get("terminated")
    return (
        set(state) == {"terminated"}
        and isinstance(death, dict)
        and death.get("reason") == "OOMKilled"
        and type(death.get("exitCode")) is int
        and death["exitCode"] == 137
    )


def fields(meta, spec, status):
    """Only retain a limit for a named Pod container with an OOM signal. Never copy raw resources."""
    state, last = status.get("state") or {}, status.get("lastState") or {}
    now = _killed(state)
    fields = {"terminated_reason": "OOMKilled"} if now else {}
    if not now and not _killed(last):
        return fields
    name = status.get("name")
    if not isinstance(name, str) or name not in BASELINE or meta.get("deletionTimestamp") is not None:
        return fields
    limit = _limit(_named(spec.get("containers"), name))
    if limit and ("resources" not in status or _limit(status) == limit):
        fields["oom_limit"] = limit
    owners = meta.get("ownerReferences")
    if (
        limit
        and isinstance(owners, list)
        and len(owners) == 1
        and isinstance(owners[0], dict)
        and owners[0].get("controller") is True
        and owners[0].get("kind") == "ReplicaSet"
        and isinstance(owners[0].get("name"), str)
        and re.fullmatch(name + r"-[a-z0-9]+", owners[0]["name"])
        and isinstance(meta.get("name"), str)
        and re.fullmatch(owners[0]["name"] + r"-[a-z0-9]+", meta["name"])
        and (
            now
            or (
                set(state) == {"waiting"}
                and isinstance(state["waiting"], dict)
                and state["waiting"].get("reason") == "CrashLoopBackOff"
            )
        )
    ):
        fields["active_oom"] = True
    return fields


def _hold(reason, proof=()):
    return Diagnosis(
        "undetermined", "other", "内存限制是否导致当前故障仍待核实", evidence=list(proof), unknowns=[reason]
    )


def diagnosis(ab, ev, namespace):
    """Return None for unrelated branches. An earlier OOM alone cannot identify the current cause."""
    pod, workload = ev.get("pod"), ev.get("workload")
    if not isinstance(pod, dict) or not isinstance(pod.get("containers"), list):
        return None
    statuses = pod["containers"]
    signals = [
        c
        for c in statuses
        if isinstance(c, dict)
        and "OOMKilled" in (c.get("last_terminated_reason"), c.get("terminated_reason"))
    ]
    if not signals:
        return None
    if any(c.get("ready") is False for c in signals):
        signals = [c for c in signals if c.get("ready") is not True]
    if len(signals) != 1:
        return _hold("多个容器有 OOMKilled 记录，需逐个核对当前状态和配置")
    row = signals[0]
    name = row.get("name")
    current = row.get("terminated_reason") == "OOMKilled"
    proof = [("state" if current else "lastState") + ".terminated.reason=OOMKilled"]
    if row.get("ready") is True:
        return _hold("曾经被终止的容器已经就绪，不能凭历史重启解释当前故障", proof)
    if (
        ab.kind != "Deployment"
        or ab.name not in BASELINE
        or name != ab.name
        or not _named(statuses, name)
        or not namespace
        or pod != ab.representative
        or not isinstance(pod.get("name"), str)
        or not re.fullmatch(name + r"-[a-z0-9]+-[a-z0-9]+", pod["name"])
    ):
        return _hold("需核对故障 Pod、控制器和发生 OOM 的容器名", proof)
    proof.insert(0, f"Pod/{pod['name']} container={name}")
    limit = row.get("oom_limit")
    if not isinstance(limit, str) or not re.fullmatch(r"[1-9][0-9]{0,8}Mi", limit):
        return _hold("需核对 Pod 实际内存限制、终止状态和退出码", proof)
    proof.append(f"limits.memory={limit}")
    if pod.get("owner") != "ReplicaSet/" + pod["name"].rsplit("-", 1)[0]:
        return _hold("可以确认该 Pod 的限制，尚未核实其控制器和当前发布版本", proof)
    if (
        row.get("active_oom") is not True
        or row.get("ready") is not False
        or ab.branch != "crash"
        or type(row.get("restarts")) is not int
        or row["restarts"] <= 0
        or (
            not current
            and (row.get("last_exit_code") != 137 or row.get("waiting_reason") != "CrashLoopBackOff")
        )
    ):
        return _hold("需核对重启后的当前状态及同一 Pod 的归属，不能仅凭上次 OOM 归因", proof)
    if (
        not isinstance(workload, dict)
        or "error" in workload
        or workload.get("truncated")
        or workload.get("kind") != ab.kind
        or workload.get("name") != name
        or workload.get("namespace") != namespace
    ):
        return _hold("缺少同一命名空间的当前 Deployment 配置", proof)
    template = _limit(_named(workload.get("containers"), name))
    if template is None:
        return _hold("当前模板缺少可核对的同名容器内存限制", proof)
    if template != limit:
        return _hold("Pod 与当前模板的限制不同，需核对发布版本", [*proof, f"template_memory={template}"])
    if int(limit[:-2]) >= BASELINE[name]:
        return _hold("限制未低于实验基线，需核查当时的内存需求和节点压力", proof)
    proof.extend([f"restarts={row['restarts']}", f"baseline.memory={BASELINE[name]}Mi"])
    return Diagnosis(
        "root_cause_found",
        CATEGORY,
        f"{name} 容器内存限制 {limit} 低于基线，结合 OOMKilled 和重启，最可能是限制过低",
        {"kind": ab.kind, "name": name, "namespace": namespace},
        proof,
        ["尚未排除用量突增或节点内存压力"],
    )


def review(proposed, supported, ev, namespace, later, *, matches_pod=None):
    """A submitted explanation may cite a historical OOM while claiming a current template fault."""
    if proposed.status == "no_fault_found" and supported:
        if any(
            c.get("ready") is False
            and (c.get("terminated_reason") == "OOMKilled" or c.get("waiting_reason") == "CrashLoopBackOff")
            for c in ev["pod"]["containers"]
        ):
            return _hold("无故障结论与容器当前的终止或退避状态冲突", supported.evidence), "conflict"
    if proposed.status != "root_cause_found" or proposed.cause_category != CATEGORY:
        return None
    if not supported:
        return _hold("所查容器缺少 OOMKilled 记录"), "missing"
    if supported.status != "root_cause_found":
        return supported, "unbound"
    expected, proof = supported.object, supported.evidence
    for event in later:
        if event.get("type") != "tool" or event.get("duplicate") or not event.get("ok"):
            continue
        args = event.get("args", {})
        if args.get("namespace") == namespace and (
            event.get("name") == "overview"
            or (
                event.get("name") == "get_pod"
                and args.get("name") == ev["pod"]["name"]
                and not (matches_pod and matches_pod(ev["pod"]))
            )
            or (event.get("name") == "get_workload" and args.get("name") == expected["name"])
        ):
            return _hold("需先核对后续读取的 Pod 或工作负载配置", proof), "changed"
    obj, citations = proposed.object or {}, proposed.evidence
    if (
        obj.get("kind") == expected["kind"]
        and obj.get("name") == expected["name"]
        and obj.get("namespace", namespace) == namespace
        and ("OOMKilled" in citations or proof[1] in citations)
        and all(item == "OOMKilled" or item in proof for item in citations)
    ):
        return supported, "verified" if proof[2] in citations else "completed"
    return _hold("诊断对象或引文与所查容器的 OOM 及内存限制不一致", proof), "unsupported"
