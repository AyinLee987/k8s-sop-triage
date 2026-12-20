"""The SOPs (sop/*.md) written as code. Used by the rule baseline and the code-SOP arm,
so both collect exactly the same evidence; the text-SOP arm gets the same SOP as prose."""
from __future__ import annotations

import json
import math
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path

from triage import (
    config_privacy,
    holmes_io,
    pod_events,
    pod_images,
    previous_log,
    redis_events,
)
from triage.agents import config_drift, worker_entry, worker_sampling

SOP_DIR = Path(__file__).resolve().parents[2] / "sop"
IMAGE_REASONS = pod_images.REASONS
CRASH_REASONS = {"CrashLoopBackOff", "RunContainerError", "StartError", "CreateContainerError"}
MOUNT_REASONS = {"ContainerCreating"}
ERROR_PATTERN = re.compile(
    r"error|exception|traceback|retry|failed|refused|timed? ?out|wrongpass|authentication|denied|not known|no module",
    re.IGNORECASE,
)


def sop_files() -> list[Path]:
    return sorted(SOP_DIR.glob("*.md"))


def sop_text(extra: str | None = None) -> str:
    """All SOP files concatenated in file-name order, plus optional appended experience notes
    (the bad-case dose experiment injects them here, i.e. "written into the skill")."""
    parts = [f"<!-- {p.name} -->\n{p.read_text(encoding='utf-8')}" for p in sop_files()]
    if extra:
        parts.append(extra)
    return "\n\n".join(parts)


@dataclass
class Abnormal:
    kind: str
    name: str
    branch: str  # "image" | "scaled_zero" | "mount" | "crash" | "not_ready"
    pods: list[dict] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)

    @property
    def representative(self) -> dict:
        if not self.pods:
            return {}

        def score(p):
            # A sibling can have more restarts but belong to a different failure branch.
            matches = _branch([p]) == self.branch
            waiting = any(c.get("waiting_reason") for c in p.get("containers", []))
            # A recovered replica may carry many more historical restarts.
            failing = self.branch == "crash" and p.get("ready") is False
            return (matches, _container_focus(p) != "history", waiting, failing,
                    p.get("restarts", 0), not p.get("ready"))
        return max(self.pods, key=score)


def owner_workload(pod: dict) -> tuple[str, str] | None:
    owner = pod.get("owner") or ""
    kind, _, name = owner.partition("/")
    if kind == "ReplicaSet":
        return "Deployment", name.rsplit("-", 1)[0]
    if kind == "StatefulSet":
        return "StatefulSet", name
    return None


# Step 2 ---------------------------------------------------------------
def overview_gap(overview: dict, namespace: str) -> str | None:
    """Missing inventory is not an empty set of anomalies."""
    if overview.get("truncated"):
        return "命名空间概览被截断，无法完整核对工作负载和 Pod"
    if ("error" in overview or overview.get("namespace") != namespace
            or not all(isinstance(overview.get(k), list) for k in ("workloads", "pods"))):
        return "未取得当前命名空间的完整工作负载和 Pod 清单"
    if not overview["workloads"]:
        return "概览中没有可核对的 Deployment 或 StatefulSet"
    return None


def find_abnormal(overview: dict) -> list[Abnormal]:
    by_workload: dict[tuple[str, str], list[dict]] = {}
    for pod in overview.get("pods", []):
        key = owner_workload(pod)
        if key:
            by_workload.setdefault(key, []).append(pod)
    found = []
    for w in overview.get("workloads", []):
        key = (w["kind"], w["name"])
        pods = by_workload.get(key, [])
        reasons = []
        if w.get("desired") == 0:  # 01-pod-common step 2: desired 0 never shows up as "ready < desired"
            found.append(Abnormal(w["kind"], w["name"], "scaled_zero", pods, [f"desired 0 ({w['kind']}/{w['name']})"]))
            continue
        if (w.get("ready") or 0) < (w.get("desired") or 0):
            reasons.append(f"ready {w.get('ready') or 0}/{w.get('desired')}")
        bad_pods = [p for p in pods if _pod_abnormal(p)]
        for p in bad_pods:
            if not p.get("ready"):
                reasons.append(f"{p['name']} not ready")
            for c in p.get("containers", []):
                subject = p["name"]
                if len(p["containers"]) > 1:
                    subject += f" container={c.get('name')}"
                if c.get("waiting_reason"):
                    reasons.append(f"{subject} waiting {c['waiting_reason']}")
                if c.get("restarts"):
                    reasons.append(f"{subject} restarts {c['restarts']}")
        if reasons:
            found.append(Abnormal(w["kind"], w["name"], _branch(bad_pods or pods), bad_pods or pods, reasons))
    order = {"image": 0, "scaled_zero": 1, "mount": 2, "crash": 3, "not_ready": 4}

    def priority(a):
        if a.branch == "crash" and a.pods and all(_container_focus(p) == "history" for p in a.pods):
            return 5
        return order.get(a.branch, 9)

    return sorted(found, key=priority)


def _pod_abnormal(p: dict) -> bool:
    return (not p.get("ready")) or p.get("restarts", 0) > 0 or any(c.get("waiting_reason") for c in p.get("containers", []))


def _container_focus(pod: dict) -> str | None:
    """Separate a live client signal from recovered helpers before deciding which log to read."""
    rows = pod.get("containers") or []
    if len(rows) < 2:
        return "unbound" if "log_container" in pod and not pod["log_container"] else None
    owner = owner_workload(pod)
    if owner not in (("Deployment", "api"), ("Deployment", "worker")):
        return None
    name = owner[1]
    if (pod.get("app") != name or pod.get("log_container") != name
            or sum(c.get("name") == name for c in rows) != 1):
        return "unbound"
    client, = (c for c in rows if c.get("name") == name)
    helpers = [c for c in rows if c is not client]
    if any(c.get("ready") is not True or c.get("waiting_reason") for c in helpers):
        return "unbound"
    if client.get("active_oom") is True:
        return None
    if pod.get("container_status_incomplete"):
        return "unbound"
    if not any(c.get("restarts") for c in helpers):
        return None
    if client.get("waiting_reason") in CRASH_REASONS:
        return None
    if client.get("ready") is True:
        return "history"
    if (client.get("ready") is False and "running_since" in client and not client.get("waiting_reason")
            and type(client.get("restarts")) is int and client["restarts"] == 0):
        return "current"
    if client.get("restarts", 0) > 0:
        return None
    return "unbound"


def _branch(pods: list[dict]) -> str:
    containers = [c for p in pods for c in p.get("containers", [])]
    if any(c.get("waiting_reason") in IMAGE_REASONS for c in containers):
        return "image"
    if any(c.get("waiting_reason") in MOUNT_REASONS for c in containers):
        return "mount"
    live = [(p, focus) for p in pods if (focus := _container_focus(p)) != "history"]
    if pods and not live:
        return "crash"
    for p, focus in live:
        if focus != "current" and any(c.get("waiting_reason") in CRASH_REASONS or c.get("restarts", 0) > 0
                                      for c in p.get("containers", [])):
            return "crash"
    return "not_ready"


# Step 3: branch-specific evidence, collected in parallel --------------------------
def _read_pod_logs(tools, pod: dict, previous: bool) -> dict:
    name = pod["name"]
    rows = pod.get("containers") or []
    target = pod.get("log_container")
    missing = {"error": "unverified_logs"}
    if "log_container" in pod or len(rows) > 1:
        if (target not in ("api", "worker", "redis") or pod.get("app") != target
                or owner_workload(pod) != ("StatefulSet" if target == "redis" else "Deployment", target)
                or sum(row.get("name") == target for row in rows) != 1):
            return missing
        log = tools.get_logs(name, previous=previous, tail=60, container=target)
        if not isinstance(log, dict) or ("error" not in log and log.get("container") != target):
            return missing
    else:
        log = tools.get_logs(name, previous=previous, tail=60)
    if isinstance(log, dict) and "container" in log and log["container"] != pod.get("app"):
        return missing
    return log


def _log_lines(log: dict, pod: str, previous: bool) -> list[str] | None:
    if (not isinstance(log, dict) or "error" in log or log.get("truncated")
            or log.get("pod") != pod or log.get("previous") is not previous):
        return None
    lines = log.get("lines")
    if "omitted_earlier_lines" in log:
        skipped = log["omitted_earlier_lines"]
        if (type(skipped) is not int or skipped <= 0 or not isinstance(lines, list)
                or not lines or skipped + len(lines) > 60):
            return None
    if isinstance(lines, list) and all(isinstance(line, str) for line in lines):
        return lines
    return None


def _branch_receipts(evidence: dict, pod: str, previous: bool) -> None:
    """Bind events and logs to the selected Pod before either agent sees the branch."""
    events = evidence["events"]
    rows = events.get("events")
    namespace = evidence["workload"].get("namespace")
    if (isinstance(rows, list) and "error" not in events and not events.get("truncated")
            and namespace and events.get("namespace") == namespace):
        # Record saturation before removing siblings. The window can hide a competing event.
        if len(rows) >= 40:
            evidence["event_window_full"] = True
        # get_events filters by a prefix. Siblings and lookalikes are not witnesses.
        evidence["events"] = {**events, "events": [
            row for row in rows if isinstance(row, dict) and row.get("object") == f"Pod/{pod}"
            and isinstance(row.get("message"), str)
            and (not pod.startswith("api-") or row.get("reason") not in ("Unhealthy", "Killing")
                 or pod_events.api_event(evidence["pod"], row))
        ]}
    else:
        evidence["events"] = {"error": "unverified_events"}
    key = "previous_logs" if previous else "logs"
    if key not in evidence:
        return
    log = evidence[key]
    if previous and previous_log.matched(log, pod):
        return
    lines = _log_lines(log, pod, previous)
    if lines is None:
        reason = log.get("error") if isinstance(log, dict) else None
        safe = reason if reason in ("timeout", "forbidden", "kubectl_failed") else "unverified_logs"
        evidence[key] = {"error": safe}
        evidence["log_gap"] = "未取得该 Pod 上一次容器日志" if previous else "未取得该 Pod 当前日志"
    elif not any(line.strip() for line in lines):
        evidence["log_gap"] = "所查容器日志没有可用行"
    elif skipped := evidence[key].get("omitted_earlier_lines"):
        evidence["log_gap"] = f"日志仅保留末尾完整行，较早的 {skipped} 行未展示"


def collect_branch_evidence(tools, ab: Abnormal) -> dict:
    pod = ab.representative
    jobs = {
        "workload": lambda: tools.get_workload(ab.kind.lower(), ab.name),
        "events": lambda: tools.get_events(object_name=pod.get("name") or ab.name),
    }
    focus = _container_focus(pod) if ab.branch in ("crash", "not_ready") else None
    if focus:
        tools.trace.add(type="sop_step", name="log_selection", pod=pod["name"], reason=focus,
                        action="current" if focus == "current" else "hold")
    # An application stream cannot explain an unrelated helper failure.
    if pod and ab.branch in ("crash", "not_ready") and focus not in ("unbound", "history"):
        previous = ab.branch == "crash"
        jobs["previous_logs" if previous else "logs"] = lambda: _read_pod_logs(tools, pod, previous)
    if ab.name == DEPENDENCY:  # 30-redis.md step 2: the dependency itself is abnormal -> check its config too
        jobs["configmap"] = lambda: tools.get_configmap(f"{DEPENDENCY}-config")
    evidence = {"workload_ref": f"{ab.kind}/{ab.name}", "branch": ab.branch, "pod": pod, "reasons": ab.reasons}
    if focus in ("unbound", "history"):
        evidence["container_gap"] = ("容器已就绪，历史重启不能解释当前业务异常" if focus == "history"
                                     else "无法将当前异常唯一归到业务容器，需逐容器核对状态和日志")
    evidence.update(_parallel(jobs))
    if pod:
        _branch_receipts(evidence, pod["name"], ab.branch == "crash")
    if ab.name == DEPENDENCY:
        evidence["events"] = redis_events.select(
            evidence["events"], ab.pods, evidence["workload"], tools.namespace
        )
    if evidence.get("configmap") and "error" not in evidence["configmap"]:
        evidence["config_diff"] = redis_conf_diff((evidence["configmap"].get("data") or {}).get("redis.conf"))
    return evidence


# Dependency handling (00-index jump rules, 10-api / 20-worker step 5, 30-redis) -------------
DEPENDENCY = "redis"
DEP_ERROR = re.compile(r"redis_unavailable|redis_retry|ConnectionError|TimeoutError|AuthenticationError|"
                       r"OutOfMemoryError|OOM command|WRONGPASS|NOAUTH|Name or service not known|connection refused",
                       re.IGNORECASE)
REDIS_BASELINE = ["bind 0.0.0.0", "protected-mode yes", "port 6379", "dir /data", "appendonly yes",
                  "appendfsync everysec", 'save ""', "maxmemory 192mb", "maxmemory-policy noeviction",
                  "include /etc/redis-auth/redis-auth.conf"]
SLOW_MS = 5000
APP_CONFIG_BASELINE = {"REDIS_HOST": "redis", "REDIS_PORT": "6379", "REDIS_TIMEOUT_SECONDS": "1",
                       "KEY_PREFIX": "tiktok-lab", "CONSUMER_GROUP": "click-workers", "PROCESSING_DELAY_MS": "300",
                       "RECLAIM_IDLE_MS": "15000", "RECLAIM_INTERVAL_MS": "1000", "READ_BLOCK_MS": "500",
                       "SHUTDOWN_SECONDS": "15"}
WORKER_COMMAND = worker_entry.BASELINE
SERVICE_BASELINE = {"api": ({"app": "api"}, "http"), "redis": ({"app": "redis"}, "redis")}
CPU_BASELINE_M = {"redis": 1000, "worker": 500, "api": 500}
# Two kubelet wordings: older "couldn't find key K in Secret ns/name"; Kubernetes 1.33 (verified on the real
# cluster) says 'for volume "auth" : references non-existent secret key: K' and leaves the object name out,
# so the object has to be looked up from the workload's volume definition.
MOUNT_FAIL = re.compile(r"couldn't find key (\S+) in (Secret|ConfigMap) (?:[\w-]+/)?([\w.-]+)"
                        r"|for volume \"([\w.-]+)\" : references non-existent (secret|config ?map) key: (\S+)",
                        re.IGNORECASE)


def has_dependency_error(text: str) -> bool:
    return bool(DEP_ERROR.search(text or ""))


def client_redis_overrides(workload: dict, *, client: str | None = None,
                           namespace: str | None = None) -> list[str] | None:
    """Literal assignments on the named client only. None means the template could not be checked."""
    if not isinstance(workload, dict) or "error" in workload or workload.get("truncated"):
        return None
    containers = workload.get("containers")
    if not isinstance(containers, list) or not all(isinstance(c, dict) for c in containers):
        return None
    if client is not None:
        if (client not in ("worker", "api") or not namespace or workload.get("namespace") != namespace
                or workload.get("kind") != "Deployment" or workload.get("name") != client):
            return None
        containers = [c for c in containers if c.get("name") == client]
    if len(containers) != 1:
        return None
    env = containers[0].get("env")
    if not isinstance(env, list) or not all(isinstance(e, str) for e in env):
        return None
    out = []
    seen = set()
    for entry in env:
        name, sep, value = entry.partition("=")
        key = name.partition(" <- ")[0]
        if key not in ("REDIS_HOST", "REDIS_PORT", "REDIS_PASSWORD"):
            continue
        if key in seen:
            return None
        seen.add(key)
        if sep and name == key:
            out.append(f"{key}={config_privacy.literal(key, value)}")
    return out


def redis_conf_diff(conf: str) -> dict:
    lines = [ln.strip() for ln in config_privacy.redis_conf(conf or "").splitlines() if ln.strip()]
    added = [ln for ln in lines if ln not in REDIS_BASELINE]
    removed = [ln for ln in REDIS_BASELINE if ln not in lines]
    maxmemory = next((ln.split(None, 1)[1] for ln in lines if ln.startswith("maxmemory ")), None)
    return {"added_or_changed": added, "missing": removed, "maxmemory": maxmemory,
            "auth_override": [ln for ln in added if ln.startswith(("requirepass ", "user ", "aclfile "))]}


def cpu_millis(value) -> float | None:
    if value is None:
        return None
    v = str(value).strip()
    try:
        return float(v[:-1]) if v.endswith("m") else float(v) * 1000
    except ValueError:
        return None


def _service_check(svc: dict, name: str) -> tuple[list[str], list[str]]:
    """Compare only fields belonging to the requested Service. Gaps are not deviations."""
    if name not in SERVICE_BASELINE:
        return [], []
    label = f"service/{name}"
    if (not isinstance(svc, dict) or "error" in svc or svc.get("truncated")
            or svc.get("name") != name):
        return [], [f"{label} 缺少可核实的对象回包"]
    selector, target = SERVICE_BASELINE[name]
    issues, gaps = [], []
    actual = svc.get("selector")
    if not isinstance(actual, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in actual.items()):
        gaps.append(f"{label} 缺少可核实的 selector")
    elif actual != selector:
        issues.append(f"{label} selector={actual}（基线 {selector}）")
    ports = svc.get("ports")
    value = (ports[0].get("targetPort") if isinstance(ports, list) and len(ports) == 1
             and isinstance(ports[0], dict) else None)
    if not ((type(value) is int and 1 <= value <= 65535) or (isinstance(value, str) and value.strip())):
        gaps.append(f"{label} 缺少唯一可核实的 targetPort")
    elif str(value) not in (target, "6379" if name == "redis" else "8000"):
        issues.append(f"{label} targetPort={value}（基线 {target}）")
    ready = svc.get("ready_endpoints")
    if "ready_endpoint_entries" in svc or "ready_endpoints_omitted" in svc:
        count = svc.get("ready_endpoint_entries")
        if ("endpoints_error" in svc or "ready_endpoints" in svc or svc.get("ready_endpoints_omitted") is not True
                or type(count) is not int or count <= 0):
            gaps.append(f"{label} 无法核实就绪端点条目数")
    elif ("endpoints_error" in svc or not isinstance(ready, list)
          or not all(isinstance(v, str) and v.strip() for v in ready)):
        gaps.append(f"{label} 缺少可核实的就绪端点列表")
    elif not ready:
        issues.append(f"{label} ready_endpoints=[]")
    return issues, gaps


def service_issues(svc: dict, name: str) -> list[str]:
    """Service selector / targetPort against the baseline in 00-index.md."""
    return _service_check(svc, name)[0]


def workload_spec_facts(workload: dict, conf: str | None = None) -> dict:
    """Spec facts the SOP compares with the baseline: command, CPU limit, data mount vs redis.conf `dir`."""
    c = ((workload or {}).get("containers") or [{}])[0]
    name = (workload or {}).get("name")
    cpu = cpu_millis(((c.get("resources") or {}).get("limits") or {}).get("cpu"))
    facts = {"command": c.get("command"), "cpu_limit": ((c.get("resources") or {}).get("limits") or {}).get("cpu"),
             "cpu_low": bool(cpu is not None and name in CPU_BASELINE_M and cpu <= CPU_BASELINE_M[name] / 10)}
    if c.get("entrypoint_hidden"):
        facts["entrypoint_hidden"] = True
    mounts = dict(m.split(" -> ", 1) for m in c.get("volumeMounts", []) if " -> " in m)
    if name == DEPENDENCY:
        conf_dir = next((ln.split(None, 1)[1] for ln in (conf or "").splitlines() if ln.strip().startswith("dir ")), None)
        facts.update({"data_mount": mounts.get("data"), "conf_dir": conf_dir,
                      "mount_mismatch": bool(conf_dir and mounts.get("data") and mounts["data"] != conf_dir)})
    return facts


def mount_failure(message: str, workload: dict | None = None) -> tuple[str, str, str] | None:
    """(missing key, object kind, object name) from a FailedMount message, or None."""
    m = MOUNT_FAIL.search(message or "")
    if not m:
        return None
    if m.group(1):
        return m.group(1), m.group(2), m.group(3)
    volume, kind, key = m.group(4), m.group(5), m.group(6)
    kind = "Secret" if kind.lower() == "secret" else "ConfigMap"
    for v in (workload or {}).get("volumes", []):
        vname, _, src = v.partition(" <- ")
        if vname == volume:
            ref = src.split(":", 1)[1].split()[0] if ":" in src else ""
            return key, kind, ref or volume
    return key, kind, volume


def app_config_diff(cm: dict) -> dict:
    data = (cm or {}).get("data") or {}
    changed = {k: f"{APP_CONFIG_BASELINE[k]} -> {data.get(k)}" for k in APP_CONFIG_BASELINE
               if k in data and data.get(k) != APP_CONFIG_BASELINE[k]}
    return {"changed": changed, "last_updated": (cm or {}).get("last_updated")}


def pod_times(overview: dict, app: str) -> list[dict]:
    return [{"name": p["name"], "created": p.get("created"), "ready": p.get("ready")}
            for p in (overview or {}).get("pods", []) if p.get("app") == app]


def baseline_checks(tools, overview: dict, app: dict) -> dict:
    """01-pod-common step 4: things that break while every Pod looks healthy."""
    jobs = {
        "app_config": lambda: tools.get_configmap("app-config"),
        "worker": lambda: tools.get_workload("deployment", "worker"),
        "service_api": lambda: tools.get_service("api"),
        "service_redis": lambda: tools.get_service(DEPENDENCY),
        "redis": lambda: tools.get_workload("statefulset", DEPENDENCY),
        "redis_config": lambda: tools.get_configmap(f"{DEPENDENCY}-config"),
    }
    r = _parallel(jobs)
    conf = ((r["redis_config"] or {}).get("data") or {}).get("redis.conf")
    entry = worker_entry.inspect(r["worker"], overview, app, owner_workload)
    api_issues, api_gaps = _service_check(r["service_api"], "api")
    redis_issues, redis_gaps = _service_check(r["service_redis"], DEPENDENCY)
    gaps = api_gaps + redis_gaps
    clock = config_drift.review(tools, overview, app, r["worker"], r["app_config"], APP_CONFIG_BASELINE, owner_workload)
    return {
        **({"config_timing": clock} if clock else {}),
        "app_config_diff": app_config_diff(r["app_config"]) if "error" not in r["app_config"] else r["app_config"],
        "worker_command": entry.get("command"),
        "worker_command_differs": None if entry["state"] == "unknown" else entry["state"] == "web",
        "worker_entry": entry,
        "service_issues": api_issues + redis_issues,
        **({"service_unknowns": gaps} if gaps else {}),
        "redis_spec": workload_spec_facts(r["redis"], conf),
        "pod_created": {"api": pod_times(overview, "api"), "worker": pod_times(overview, "worker")},
    }


def follow_dependency(tools, overview: dict | None = None) -> dict:
    """30-redis.md as code: workload, pods, Service, redis-config diff, spec facts, recent events."""
    jobs = {
        "workload": lambda: tools.get_workload("statefulset", DEPENDENCY),
        "configmap": lambda: tools.get_configmap(f"{DEPENDENCY}-config"),
        "events": lambda: tools.get_events(object_name=DEPENDENCY),
        "service": lambda: tools.get_service(DEPENDENCY),
    }
    out = _parallel(jobs)
    w = out["workload"]
    out["desired_replicas"] = w.get("desired") if "error" not in w else None
    out["ready_replicas"] = w.get("ready") if "error" not in w else None
    out["pods"] = [p for p in (overview or {}).get("pods", []) if owner_workload(p) == ("StatefulSet", DEPENDENCY)]
    out["events"] = redis_events.select(out["events"], out["pods"], w, (overview or {}).get("namespace"))
    conf = ((out["configmap"] or {}).get("data") or {}).get("redis.conf")
    out["config_diff"] = redis_conf_diff(conf) if conf else None
    redis_ready = any(p.get("ready") for p in out["pods"])
    # empty endpoints only point at the Service when redis itself is ready (30-redis step 3)
    issues, gaps = _service_check(out["service"], DEPENDENCY)
    if gaps:
        out["service_unknowns"] = gaps
    out["service_issues"] = [i for i in issues if redis_ready or not i.endswith("ready_endpoints=[]")]
    out["spec"] = workload_spec_facts(w if "error" not in w else {}, conf)
    events = out["events"].get("events", [])
    out["probe_auth_failures"] = [e["message"] for e in events if redis_events.readiness_auth(e)][:3]
    out["mount_failures"] = [e["message"] for e in events if e.get("type") == "Warning"
                             and e.get("reason") == "FailedMount" and MOUNT_FAIL.search(e["message"])][:3]
    out["mount_failure"] = mount_failure(out["mount_failures"][0], w if "error" not in w else {}) if out["mount_failures"] else None
    out["client_pods"] = {"api": pod_times(overview, "api"), "worker": pod_times(overview, "worker")}
    return out


@dataclass(frozen=True)
class _WorkerEvent:
    consuming: bool = False
    started: bool = False
    slow: bool = False
    timing_gap: bool = False
    elapsed_ms: Decimal | None = None


def _worker_event(line: str) -> _WorkerEvent:
    """Inspect the raw Pod line, before adding a display prefix or combining samples."""
    if not line.lstrip().startswith("{"):
        return _WorkerEvent()
    try:
        # Use decimal comparisons so rounding cannot move a sample across SLOW_MS.
        obj = json.loads(line, object_pairs_hook=holmes_io._unique, parse_constant=holmes_io._invalid_number,
                         parse_float=Decimal, parse_int=Decimal)
    except (ValueError, InvalidOperation, RecursionError):
        return _WorkerEvent(timing_gap="committed" in line or "elapsed_ms" in line)
    # The lab emits phase. Legacy traces use event. A detail field is neither.
    phase = obj.get("phase", obj.get("event"))
    if "event" in obj and obj["event"] != phase:
        return _WorkerEvent(timing_gap="committed" in (phase, obj["event"]))
    if phase != "committed":
        return _WorkerEvent(consuming=phase in ("claimed", "acked"), started=phase == "started")
    if "phase" not in obj and "elapsed_ms" not in obj:
        # Old fixtures contain activity markers with no timing measurement.
        return _WorkerEvent(consuming=True)
    value = obj.get("elapsed_ms")
    if not isinstance(value, Decimal) or not value.is_finite() or not math.isfinite(value) or value < 0:
        return _WorkerEvent(consuming=True, timing_gap=True)
    return _WorkerEvent(consuming=True, slow=value >= SLOW_MS, elapsed_ms=value)


def slow_lines(lines: list[str]) -> list[str]:
    """Retain the original JSON lines for supported, slow worker commits."""
    return [line for line in lines if _worker_event(line).slow]


# Step 4: application logs when every workload looks healthy ------------------------
PODS_PER_WORKLOAD = 3


def collect_app_logs(tools, overview: dict, *, symptom: str = "") -> dict:
    """Step 4. Reads up to PODS_PER_WORKLOAD pods of each workload: errors often sit on only the replica that
    served the failing requests (found on the real cluster, R01: one api pod clean, the other full of errors)."""
    pods_by_workload: dict[str, list[dict]] = {}
    for pod in overview.get("pods", []):
        key = owner_workload(pod)
        if key:
            pods_by_workload.setdefault(f"{key[0]}/{key[1]}", []).append(pod)
    selected = {ref: pods[:PODS_PER_WORKLOAD] for ref, pods in pods_by_workload.items()}
    sampled = {ref: [p["name"] for p in pods] for ref, pods in selected.items()}
    jobs = {(ref, p["name"]): (lambda p=p: _read_pod_logs(tools, p, False))
            for ref, pods in selected.items() for p in pods}
    return worker_sampling.review(tools, overview, owner_workload, symptom, sampled, _parallel(jobs), _app_samples)


def _app_samples(pods_by_workload: dict, per_pod: dict) -> dict:
    """Reduce exactly the fetched receipts, retaining fast counterexamples as well as slow commits."""
    results, errors, slow, dependencies = {}, {}, {}, {}
    gaps = []
    consuming = False
    started = set()
    minimum = None
    for ref, names in pods_by_workload.items():
        merged, channel_errors, dependency, delayed = [], [], [], []
        for name in names:
            lines = _log_lines(per_pod[(ref, name)], name, False)
            if lines is None or not any(ln.strip() for ln in lines):
                gaps.append(f"{ref} 的 Pod/{name} 缺少可核实的当前日志")
                continue
            if skipped := per_pod[(ref, name)].get("omitted_earlier_lines"):
                gaps.append(f"{ref} 的 Pod/{name} 有 {skipped} 行较早日志未展示")
            timing_gap = False
            for line in lines:
                tagged = f"[{name}] {line}"
                merged.append(tagged)
                if ref == "Deployment/worker":
                    event = _worker_event(line)
                    consuming |= event.consuming
                    if event.started:
                        started.add(name)
                    timing_gap |= event.timing_gap
                    if event.elapsed_ms is not None:
                        # Configured delay is integral, so flooring preserves the comparison.
                        measured = int(event.elapsed_ms)
                        minimum = measured if minimum is None else min(measured, minimum)
                    if event.slow:
                        delayed.append(tagged)
                # Tool errors and Pod names are not application log messages.
                if has_dependency_error(line):
                    dependency.append(tagged)
                    channel_errors.append(tagged)
                elif ERROR_PATTERN.search(line):
                    channel_errors.append(tagged)
            if timing_gap:
                gaps.append(f"{ref} 的 Pod/{name} 存在无法核实的处理耗时")
        results[ref] = {"pods": names, "lines": merged}
        if channel_errors:
            errors[ref] = channel_errors[-15:]
        if dependency:
            dependencies[ref] = dependency[-15:]
            if dependency[-1] not in errors[ref]:
                errors[ref] = [dependency[-1], *errors[ref][-14:]]
        if delayed:
            slow[ref] = delayed[-5:]
    return {"logs": results, "error_lines": errors, "slow_lines": slow,
            "dependency_lines": dependencies, "log_gaps": gaps, "worker_consuming": consuming,
            "worker_min_ms": minimum, "worker_started_pods": sorted(started)}


def _parallel(jobs: dict) -> dict:
    with ThreadPoolExecutor(max_workers=max(1, min(4, len(jobs)))) as pool:
        futures = {k: pool.submit(fn) for k, fn in jobs.items()}
        return {k: f.result() for k, f in futures.items()}
