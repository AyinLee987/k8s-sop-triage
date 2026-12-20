"""Read-only tool layer shared by all three arms.

Read-only is enforced twice: this module only ever issues `get` / `logs`, and
the runner it is given uses the RBAC-restricted kubeconfig (k8s/rbac-diag.yaml).
Every call is charged to the budget, time-bounded, de-duplicated and traced.
"""
from __future__ import annotations

import json
import re
import threading
import time
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, field

from triage import (
    config_privacy,
    endpoint_readiness,
    entrypoints,
    holmes_io,
    pod_events,
    pod_images,
    pod_memory,
    previous_log,
    redis_events,
    redis_source,
)
from triage.budget import Budget, BudgetExceeded
from triage.config_activity import clocks
from triage.log_time import timestamp_ns

MAX_CHARS = 6000


@dataclass
class Trace:
    events: list[dict] = field(default_factory=list)

    def add(self, **event) -> None:
        event.setdefault("t", round(time.time(), 3))
        self.events.append(event)


# ---------- summarizers (pure functions on kubectl JSON; also used by the rule/code arms) ----------

def _log_scope(meta: dict, spec: dict, containers: list[dict]) -> dict:
    """A Pod may have a different kubectl default, even when only one status has arrived."""
    app = (meta.get("labels") or {}).get("app")
    specs = spec.get("containers", [])
    if not isinstance(specs, list) or not all(isinstance(row, dict) for row in specs):
        return {"log_container": None}
    declared = [c.get("name") for c in specs]
    reported = [c.get("name") for c in containers]
    annotations = meta.get("annotations") or {}
    if not isinstance(annotations, dict):
        return {"log_container": None}
    default = annotations.get("kubectl.kubernetes.io/default-container")
    if (len(declared) <= 1 and len(reported) <= 1 and (not default or default == app)
            and (not declared or declared == [app]) and (not reported or reported == [app])):
        return {}
    # Do not forward arbitrary annotation text. None explicitly marks an unresolved target.
    matched = app in ("api", "worker", "redis") and declared.count(app) == reported.count(app) == 1
    out = {"log_container": app if matched else None}
    if (not all(isinstance(n, str) and n for n in declared)
            or len(set(declared)) != len(declared) or len(declared) != len(reported)
            or not all(isinstance(n, str) for n in reported) or set(declared) != set(reported)):
        out["container_status_incomplete"] = True
    return out


def summarize_pod(pod: dict) -> dict:
    meta, spec, status = pod.get("metadata", {}), pod.get("spec", {}), pod.get("status", {})
    containers = []
    for cs in status.get("containerStatuses", []) or []:
        state, last = cs.get("state", {}), cs.get("lastState", {})
        entry = {"name": cs.get("name"), "ready": cs.get("ready"), "restarts": cs.get("restartCount", 0)}
        if "waiting" in state:
            entry["waiting_reason"] = state["waiting"].get("reason")
            entry["waiting_message"] = entrypoints.waiting(cs.get("name"), state["waiting"])
            if image := pod_images.waiting_image(meta, spec, cs):
                entry["waiting_image"] = image
            if command := entrypoints.failed_worker(meta, spec, cs):
                entry["startup_command"] = command
        if "running" in state:
            entry["running_since"] = state["running"].get("startedAt")
        if "terminated" in last:
            entry["last_terminated_reason"] = last["terminated"].get("reason")
            entry["last_exit_code"] = last["terminated"].get("exitCode")
        entry.update(pod_memory.fields(meta, spec, cs))
        containers.append(entry)
    ready = all(c.get("ready") for c in containers) if containers else False
    return {
        "name": meta.get("name"),
        "app": (meta.get("labels") or {}).get("app"),
        "owner": _owner(meta),
        **_log_scope(meta, spec, containers),
        **redis_events.pod_fields(meta),
        **pod_events.api_fields(meta),
        **(pod_events.identity(meta) if any(c.get("oom_limit") for c in containers) else {}),
        **config_privacy.api_probe_targets(meta, spec),
        **entrypoints.worker_delay(meta, spec),
        "created": meta.get("creationTimestamp"),
        "phase": status.get("phase"),
        "ready": ready,
        "restarts": sum(c["restarts"] for c in containers),
        "containers": containers,
        "node": spec.get("nodeName"),
    }


def _owner(meta: dict) -> str | None:
    refs = meta.get("ownerReferences") or []
    return f"{refs[0].get('kind')}/{refs[0].get('name')}" if refs else None


def summarize_container_spec(c: dict) -> dict:
    env = []
    for e in c.get("env", []) or []:
        if "value" in e:
            env.append(f"{e['name']}={config_privacy.literal(e['name'], e['value'])}")
        elif "valueFrom" in e:
            src = e["valueFrom"]
            ref = src.get("secretKeyRef") or src.get("configMapKeyRef") or src.get("fieldRef") or {}
            kind = next(iter(src.keys()), "valueFrom")
            env.append(f"{e['name']} <- {kind}:{ref.get('name', ref.get('fieldPath', ''))}/{ref.get('key', '')}".rstrip("/"))
    sources = c.get("envFrom") or []
    source_names = [ref["name"] for source in sources if isinstance(source, dict)
                    for key in ("configMapRef", "secretRef")
                    if isinstance(ref := source.get(key), dict) and isinstance(ref.get("name"), str)]
    out = {
        "name": c.get("name"),
        "image": c.get("image") if "image" not in c or pod_images.reference(c["image"]) else config_privacy.HIDDEN,
        "imagePullPolicy": c.get("imagePullPolicy"),
        **entrypoints.summary(c),
        "env": env,
        "envFrom": source_names,
        "resources": c.get("resources"),
        "ports": [{k: p.get(k) for k in ("name", "containerPort") if k in p} for p in c.get("ports", []) or []],
        "volumeMounts": [f"{m.get('name')} -> {m.get('mountPath')}" for m in c.get("volumeMounts", []) or []],
    }
    # A name alone cannot distinguish an unprefixed ConfigMap from a Secret.
    if (sources == [{"configMapRef": {"name": "app-config"}}]
            and not any(e.get("name") == "KEY_PREFIX" for e in c.get("env") or [])):
        out["prefix_from_app_config"] = True
    for probe in ("livenessProbe", "readinessProbe", "startupProbe"):
        if c.get(probe):
            out[probe] = config_privacy.probe(c[probe])
    return {k: v for k, v in out.items() if v not in (None, [], {})}


def summarize_workload(obj: dict) -> dict:
    meta, spec, status = obj.get("metadata", {}), obj.get("spec", {}), obj.get("status", {})
    template = spec.get("template", {}).get("spec", {})
    return {
        "kind": obj.get("kind"),
        "name": meta.get("name"),
        "namespace": meta.get("namespace"),
        "desired": spec.get("replicas"),
        "ready": status.get("readyReplicas", 0),
        "available": status.get("availableReplicas", 0),
        "updated": status.get("updatedReplicas", 0),
        "selector": (spec.get("selector") or {}).get("matchLabels"),
        "containers": [summarize_container_spec(c) for c in template.get("containers", [])],
        "volumes": [_volume(v) for v in template.get("volumes", []) or []]
                   + [f"{t.get('metadata', {}).get('name')} <- volumeClaimTemplate"
                      for t in spec.get("volumeClaimTemplates", []) or []],
        "conditions": [
            {k: c.get(k) for k in ("type", "status", "reason", "message")}
            for c in status.get("conditions", []) or []
        ],
    }


def _volume(v: dict) -> str:
    """Volume source by reference only (ConfigMap / Secret name and item keys); never contents."""
    for kind in ("configMap", "secret", "persistentVolumeClaim", "emptyDir"):
        if kind in v:
            src = v[kind] or {}
            ref = src.get("name") or src.get("secretName") or src.get("claimName") or ""
            keys = [i.get("key") for i in src.get("items", []) or []]
            return f"{v.get('name')} <- {kind}:{ref}" + (f" keys={keys}" if keys else "")
    return f"{v.get('name')} <- other"


def summarize_service(svc: dict) -> dict:
    spec = svc.get("spec", {})
    return {
        "name": svc.get("metadata", {}).get("name"),
        "type": spec.get("type"),
        "selector": spec.get("selector"),
        "ports": [{k: p.get(k) for k in ("name", "port", "targetPort")} for p in spec.get("ports", []) or []],
    }


def summarize_configmap(cm: dict) -> dict:
    data = {key: config_privacy.config_value(key, value) for key, value in (cm.get("data") or {}).items()}
    meta = cm.get("metadata", {})
    last, prefix = clocks(meta)
    clipped = [k for k, value in data.items() if len(value) > 2000]
    return {"name": meta.get("name"), "namespace": meta.get("namespace"),
            "last_updated": last,
            **({"key_prefix_activity": prefix} if prefix and "KEY_PREFIX" in data and "KEY_PREFIX" not in clipped else {}),
            **({"clipped_keys": clipped} if clipped else {}),
            "data": {k: (v if len(v) <= 2000 else v[:2000] + "…") for k, v in data.items()}}


def summarize_events(items: list[dict], since: str | None = None, object_name: str | None = None,
                     *, namespace: str | None = None) -> list[dict]:
    out = []
    cutoff = timestamp_ns(since)
    for e in items:
        if not isinstance(e, dict):
            continue
        involved, meta = e.get("involvedObject", {}), e.get("metadata", {})
        if not isinstance(involved, dict) or not isinstance(meta, dict):
            continue
        if namespace and any(m.get("namespace", namespace) != namespace for m in (meta, involved)):
            continue
        name = involved.get("name", "")
        if not isinstance(name, str) or (object_name and not name.startswith(object_name)):
            continue
        ts = e.get("lastTimestamp") or e.get("eventTime") or e.get("firstTimestamp") or ""
        instant = timestamp_ns(ts)
        if since and (cutoff is None or instant is None or instant < cutoff):
            continue
        out.append((instant, {
            "time": ts,
            "type": e.get("type"),
            "reason": e.get("reason"),
            "object": f"{involved.get('kind')}/{name}",
            "message": config_privacy.event_message(e.get("reason"), e.get("message"))[:300],
            "count": e.get("count") or 1,
            **redis_events.event_fields(involved),
            **pod_events.api_event_fields(involved),
        }))
    out.sort(key=lambda x: (x[0] is not None, x[0]), reverse=True)
    return [event for _, event in out[:40]]


# ---------- the tool layer ----------

def _observed_container(matches: list[dict], detail: dict | None) -> str | None:
    if len(matches) != 1:
        return None
    pod = matches[0]
    app = pod.get("log_container")
    if app not in ("api", "worker", "redis") or pod.get("app") != app or pod.get("container_status_incomplete"):
        return None
    name, owner = pod["name"], pod.get("owner")
    if app == "redis":
        if owner != "StatefulSet/redis" or not re.fullmatch(r"redis-[0-9]+", name):
            return None
    elif (not re.fullmatch(rf"{app}-[a-z0-9]+-[a-z0-9]+", name)
          or owner != "ReplicaSet/" + name.rsplit("-", 1)[0]):
        return None
    if detail is not None and not holmes_io._same_json(detail, pod):
        return None
    if any(c.get("name") != app and (c.get("ready") is not True or c.get("waiting_reason"))
           for c in pod["containers"]):
        return None
    return app


def _short_overview(overview: dict) -> dict:
    """Keep every object and branch input. Disclose omitted display fields."""
    pods = []
    for source in overview["pods"]:
        pod = {key: value for key, value in source.items() if key != "node"}
        pod["containers"] = [
            {key: value for key, value in container.items() if key != "running_since"}
            for container in source["containers"]
        ]
        pods.append(pod)
    return {**overview, "pods": pods,
            "omitted_fields": ["pods[].node", "pods[].containers[].running_since"]}


def _bounded_reply(name: str, result: dict, limit: int) -> tuple[dict, int]:
    # A supplementary count must never evict the list or force truncation.
    field_name = endpoint_readiness.POD_UID_COUNT
    if name != "get_service" or field_name not in result:
        return _primary_reply(name, result, limit)
    base = result.copy()
    count = base.pop(field_name)
    primary, size = _primary_reply(name, base, limit)
    if not primary.get("truncated"):
        richer = {**primary, field_name: count}
        length = len(json.dumps(richer, ensure_ascii=False))
        if length <= limit:
            return richer, length
    return primary, size


def _repeat_service(replay: dict, limit: int) -> dict:
    """Keep primary fields first. The call trace always records a cache hit."""
    if len(json.dumps(replay, ensure_ascii=False)) <= limit:
        return deepcopy(replay)
    replay.pop(endpoint_readiness.POD_UID_COUNT, None)
    for note in (replay["note"], "缓存"):
        replay["note"] = note
        if len(json.dumps(replay, ensure_ascii=False)) <= limit:
            return deepcopy(replay)
    del replay["note"]
    return deepcopy(replay)


def _primary_reply(name: str, result: dict, limit: int) -> tuple[dict, int]:
    """Try a documented smaller representation before marking a reply unreadable."""
    def encode(value):
        return json.dumps(value, ensure_ascii=False)

    text = encode(result)
    if len(text) <= limit:
        return result, len(text)
    small = None
    if name == "overview" and result.get("pods"):
        small = _short_overview(result)
    elif name == "get_service" and result.get("ready_endpoints"):
        ready = result["ready_endpoints"]
        if all(isinstance(value, str) and value.strip() for value in ready):
            small = {k: v for k, v in result.items() if k != "ready_endpoints"}
            small.update(ready_endpoint_entries=len(ready), ready_endpoints_omitted=True)
    elif name == "get_logs" and result.get("lines"):
        # Keep a contiguous suffix. Include JSON escaping, separators and the
        # omission count. Never skip a newer line in order to show an older one.
        lines = result["lines"]
        size = len(encode({**result, "lines": [], "omitted_earlier_lines": 0})) - 1
        start = len(lines)
        for i in range(len(lines) - 1, 0, -1):
            size += len(encode(lines[i])) + (2 if i < len(lines) - 1 else 0)
            if size + len(str(i)) > limit:
                break
            start = i
        if start < len(lines):
            small = {**result, "lines": lines[start:], "omitted_earlier_lines": start}
    if small is not None:
        length = len(encode(small))
        if length <= limit:
            return small, length
    return {"truncated": True, "content": text[:limit]}, limit


class ReadOnlyTools:
    """Tool schemas exposed to the LLM arms live in TOOL_SPECS; method names match."""

    def __init__(self, runner, namespace: str, budget: Budget, trace: Trace | None = None,
                 events_since: str | None = None, max_chars: int = MAX_CHARS, *,
                 count_pod_refs: bool = False):
        if type(count_pod_refs) is not bool:
            raise TypeError("count_pod_refs must be a boolean")
        self._count_pod_refs = count_pod_refs
        self.runner = runner
        self.namespace = namespace
        self.budget = budget
        self.trace = trace or Trace()
        self.events_since = events_since
        self.max_chars = max_chars
        self._cache: dict[str, dict] = {}
        self._lock = threading.Lock()
        self._route_review = None

    @contextmanager
    def watch_api_route(self, review):
        """Limit raw evidence checks to one fresh investigation, including parallel reads."""
        with self._lock:
            active = self._route_review is None and not self._cache
            if active:
                self._route_review = review
        try:
            yield review if active else None
        finally:
            if active:
                with self._lock:
                    self._route_review = None

    def matches_pod_read(self, pod: dict) -> bool:
        """Compare the bounded result of a later get_pod to the original overview, without another query."""
        key = json.dumps(["get_pod", {"name": pod["name"], "namespace": self.namespace}],
                         sort_keys=True, ensure_ascii=False)
        with self._lock:
            data = self._cache.get(key)
            return (data is not None and pod_events.same_instance(pod, data)
                    and holmes_io._same_json(data, pod))

    # Public tools ------------------------------------------------------------
    def overview(self, namespace: str | None = None) -> dict:
        ns = namespace or self.namespace
        return self._call("overview", {"namespace": ns}, lambda t: self._overview(ns, t))

    def get_workload(self, kind: str, name: str, namespace: str | None = None) -> dict:
        ns = namespace or self.namespace
        kind = kind.lower()
        return self._call("get_workload", {"kind": kind, "name": name, "namespace": ns},
                          lambda t: self._get_json([kind, name], ns, t, summarize_workload))

    def get_pod(self, name: str, namespace: str | None = None) -> dict:
        ns = namespace or self.namespace
        return self._call("get_pod", {"name": name, "namespace": ns},
                          lambda t: self._get_json(["pod", name], ns, t, summarize_pod))

    def get_logs(self, pod: str, previous: bool = False, tail: int = 60, namespace: str | None = None,
                 *, container: str | None = None) -> dict:
        ns = namespace or self.namespace
        tail = max(1, min(int(tail), 200))
        args = {"pod": pod, "previous": bool(previous), "tail": tail, "namespace": ns}
        if container is not None:
            if (not isinstance(container, str) or len(container) > 63
                    or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", container)):
                return {"error": "bad_arguments", "message": "Invalid container name"}
            args["container"] = container
        return self._call("get_logs", args, lambda t: self._logs(pod, bool(previous), tail, ns, t, container))

    def get_events(self, namespace: str | None = None, object_name: str | None = None) -> dict:
        ns = namespace or self.namespace
        return self._call("get_events", {"namespace": ns, "object_name": object_name},
                          lambda t: self._events(ns, object_name, t))

    def get_service(self, name: str, namespace: str | None = None) -> dict:
        ns = namespace or self.namespace
        return self._call("get_service", {"name": name, "namespace": ns}, lambda t: self._service(name, ns, t))

    def get_configmap(self, name: str, namespace: str | None = None) -> dict:
        ns = namespace or self.namespace
        return self._call("get_configmap", {"name": name, "namespace": ns},
                          lambda t: self._configmap(name, ns, t))

    def dispatch(self, name: str, args: dict) -> dict:
        spec = _REQUESTS.get(name) if isinstance(name, str) else None
        if spec is None:
            return {"error": "unknown_tool", "message": "Choose a tool from the declared list"}
        if issue := _argument_issue(spec, args):
            # Never save arbitrary argument text or forward it to a subprocess.
            # A rejected intent spends model budget, but is not a tool read.
            self.trace.add(type="tool_rejected", name=name, reason="bad_arguments", field=issue[0])
            return {"error": "bad_arguments", "message": issue[1]}
        if name == "get_logs":
            return self._dispatch_logs(args)
        return getattr(self, name)(**args)

    def _dispatch_logs(self, args: dict) -> dict:
        """Use only a previously returned inventory. No implicit cluster reads or change to the user's intent."""
        ns = args.get("namespace", self.namespace)
        name = args["pod"]
        inventory_key = json.dumps(["overview", {"namespace": ns}], sort_keys=True, ensure_ascii=False)
        pod_key = json.dumps(["get_pod", {"name": name, "namespace": ns}], sort_keys=True, ensure_ascii=False)
        with self._lock:
            overview = self._cache.get(inventory_key, {})
            detail = self._cache.get(pod_key)
        matches = [p for p in overview.get("pods", []) if p.get("name") == name]
        if not any("log_container" in p for p in matches):
            return self.get_logs(**args)
        target = _observed_container(matches, detail) if overview.get("namespace") == ns else None
        if not target:
            self.trace.add(type="tool_rejected", name="get_logs", reason="unverified_container", field="pod")
            return {"error": "unverified_container", "message": "无法唯一核实多容器 Pod 的业务日志来源"}
        self.trace.add(type="sop_step", name="log_target", action="select", pod=name, container=target,
                       namespace=ns, source="overview")
        response = self.get_logs(**args, container=target)
        if ("error" not in response and (response.get("container") != target or response.get("pod") != name
                or response.get("previous") is not args.get("previous", False) or response.get("truncated"))):
            return {"error": "unverified_logs", "message": "容器日志回执不完整或与所查目标不符"}
        return response

    # Internals ---------------------------------------------------------------
    def _call(self, name: str, args: dict, fn) -> dict:
        key = json.dumps([name, args], sort_keys=True, ensure_ascii=False)
        with self._lock:  # the code-SOP arm collects evidence in parallel threads
            if key in self._cache:
                self.budget.note_duplicate()
                self.trace.add(type="tool", name=name, args=args, duplicate=True)
                replay = {**self._cache[key], "note": "重复调用：参数与之前完全相同，返回缓存结果"}
                if name in ("overview", "get_pod"):
                    return deepcopy(replay)
                if name == "get_logs" and "container" in args:
                    if len(json.dumps(replay, ensure_ascii=False)) > self.max_chars:
                        del replay["note"]
                    return deepcopy(replay)
                if name == "get_service" and self._count_pod_refs:
                    return _repeat_service(replay, self.max_chars)
                return replay
            timeout = self.budget.charge_tool()
        started = time.monotonic()
        result = fn(timeout)
        result, length = _bounded_reply(name, result, self.max_chars)
        reductions = {k: result[k] for k in ("truncated", "omitted_earlier_lines", "ready_endpoint_entries",
                                             "omitted_fields") if k in result}
        with self._lock:
            isolate = (name in ("overview", "get_pod") or (name == "get_service" and self._count_pod_refs)
                       or (name == "get_logs" and "container" in args))
            self._cache[key] = deepcopy(result) if isolate else result
            self.trace.add(type="tool", name=name, args=args, ms=round((time.monotonic() - started) * 1000),
                           ok="error" not in result, chars=length, **reductions)
        return result

    def _run_json(self, args: list[str], ns: str, timeout: float):
        res = self.runner.run(["-n", ns, *args, "-o", "json"], timeout=timeout)
        if not res.ok:
            return None, _error(res)
        try:
            data = holmes_io.parse_object(res.stdout)
            if not holmes_io._same_json(data, data):
                raise ValueError("invalid object")
            return data, None
        except (ValueError, TypeError, RecursionError, OverflowError):
            # A malformed document has not passed the field-specific privacy filters.
            return None, {"error": "bad_output", "message": "Invalid kubectl JSON object"}

    def _get_json(self, args, ns, timeout, summarize):
        data, err = self._run_json(["get", *args], ns, timeout)
        return err or summarize(data)

    def _configmap(self, name: str, ns: str, timeout: float) -> dict:
        args = ["get", "configmap", name]
        if name == "app-config":
            args.append("--show-managed-fields")
        cm, err = self._run_json(args, ns, timeout)
        if err:
            return err
        meta = cm.get("metadata") if isinstance(cm, dict) else None
        data = cm.get("data", {}) if isinstance(cm, dict) else None
        if (not isinstance(meta, dict) or meta.get("name") != name or meta.get("namespace") != ns
                or cm.get("kind") != "ConfigMap" or cm.get("apiVersion", "v1") != "v1"
                or not isinstance(data, dict) or not all(isinstance(v, str) for v in data.values())):
            return {"error": "bad_output", "message": "Invalid ConfigMap response for the requested object"}
        return summarize_configmap(cm)

    def _overview(self, ns: str, timeout: float) -> dict:
        data, err = self._run_json(["get", "deployments,statefulsets,pods,services"], ns, timeout)
        if err:
            return err
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            return {"error": "bad_output", "message": "Missing inventory list"}
        out = {"namespace": ns, "workloads": [], "pods": [], "services": []}
        for item in data["items"]:
            meta = item.get("metadata") if isinstance(item, dict) else None
            if (not isinstance(meta, dict) or not meta.get("name") or meta.get("namespace", ns) != ns
                    or item.get("kind") not in ("Deployment", "StatefulSet", "Pod", "Service")):
                return {"error": "bad_output", "message": "Unexpected inventory object"}
            kind = item.get("kind")
            if kind in ("Deployment", "StatefulSet"):
                w = summarize_workload(item)
                out["workloads"].append({k: w[k] for k in ("kind", "name", "desired", "ready", "available", "updated")})
            elif kind == "Pod":
                out["pods"].append(summarize_pod(item))
            elif kind == "Service":
                out["services"].append(summarize_service(item))
        if self._route_review is not None:
            self._route_review.overview(data, ns)
        changes = redis_source.differences(data["items"], ns)
        if changes:
            # Do not evict a single original field or trigger short mode for optional hints.
            richer = {**out, "pods": [
                {**pod, redis_source.SOURCE_FIELD: changes[pod["name"]]} if pod["name"] in changes else pod
                for pod in out["pods"]
            ]}
            if len(json.dumps(richer, ensure_ascii=False)) <= self.max_chars:
                return richer
        return out

    def _logs(self, pod: str, previous: bool, tail: int, ns: str, timeout: float,
              container: str | None = None) -> dict:
        args = ["-n", ns, "logs", pod, f"--tail={tail}"]
        if container is not None:
            args.extend(["-c", container])
        if previous:
            args.append("--previous")
        res = self.runner.run(args, timeout=timeout)
        if not res.ok:
            missing = previous_log.classify(res, pod, previous) if container in (None, "worker") else None
            return missing or _error(res)
        return {"pod": pod, "previous": previous, **({"container": container} if container else {}),
                "lines": res.stdout.splitlines()[-tail:]}

    def _events(self, ns: str, object_name: str | None, timeout: float) -> dict:
        data, err = self._run_json(["get", "events"], ns, timeout)
        if err:
            return err
        return {"namespace": ns, "events": summarize_events(data.get("items", []), self.events_since, object_name, namespace=ns)}

    def _service(self, name: str, ns: str, timeout: float) -> dict:
        svc, err = self._run_json(["get", "service", name], ns, timeout)
        if err:
            return err
        meta = svc.get("metadata") if isinstance(svc, dict) else None
        if (not isinstance(meta, dict) or meta.get("name") != name or meta.get("namespace", ns) != ns
                or svc.get("kind") != "Service" or svc.get("apiVersion", "v1") != "v1"
                or "deletionTimestamp" in meta
                or not isinstance(svc.get("spec"), dict)):
            return {"error": "bad_output", "message": "Service response does not match the requested object"}
        ports = svc["spec"].get("ports", [])
        if not isinstance(ports, list) or not all(isinstance(port, dict) for port in ports):
            return {"error": "bad_output", "message": "Invalid Service port list"}
        out = summarize_service(svc)
        slices, err = self._run_json(["get", "endpointslices", "-l", f"kubernetes.io/service-name={name}"], ns, timeout)
        if err:
            out["endpoints_error"] = err
            return out
        ready = endpoint_readiness.ready_entries(slices, ns, name, service_uid=meta.get("uid"))
        if ready is None or not all(ready):
            out["endpoints_error"] = {"error": "bad_output", "message": "Cannot verify EndpointSlice reply"}
        else:
            out["ready_endpoints"] = ready
            if self._count_pod_refs:
                count = endpoint_readiness.distinct_ready_pod_refs(svc, slices, ns)
                if count is not None:
                    out[endpoint_readiness.POD_UID_COUNT] = count
            if name == "api" and self._route_review is not None:
                self._route_review.service(svc, slices, ns)
        return out


def _error(res) -> dict:
    if res.timed_out:
        return {"error": "timeout", "message": "kubectl call timed out"}
    if res.forbidden:
        return {"error": "forbidden", "message": "kubectl access denied"}
    return {"error": "kubectl_failed", "message": "kubectl command failed"}


def _fn(name: str, description: str, properties: dict, required: list[str]) -> dict:
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": properties, "required": required},
    }}


_NS = {"namespace": {"type": "string", "description": "可选；默认是本次排查的命名空间"}}
TOOL_SPECS = [
    _fn("overview", "列出命名空间内的 Deployment、StatefulSet、Pod（含状态、重启、等待原因、上次终止原因）和 Service。", dict(_NS), []),
    _fn("get_workload", "查看一个 Deployment 或 StatefulSet 的规格（镜像、命令、环境变量、资源、探针、挂载的卷）和状态。",
        {"kind": {"type": "string", "enum": ["deployment", "statefulset"]}, "name": {"type": "string"}, **_NS}, ["kind", "name"]),
    _fn("get_pod", "查看一个 Pod 的状态摘要（含创建时间）。", {"name": {"type": "string"}, **_NS}, ["name"]),
    _fn("get_logs", "读取 Pod 日志。previous=true 读上一次运行（已退出容器）的日志。",
        {"pod": {"type": "string"}, "previous": {"type": "boolean"}, "tail": {"type": "integer"}, **_NS}, ["pod"]),
    _fn("get_events", "列出命名空间最近的事件，可按对象名前缀过滤。", {"object_name": {"type": "string"}, **_NS}, []),
    _fn("get_service", "查看 Service 的 selector、端口和当前就绪的 endpoints。", {"name": {"type": "string"}, **_NS}, ["name"]),
    _fn("get_configmap", "查看 ConfigMap 的内容。app-config 可提供字段管理时间，不能据此确认某键的实改时间或进程加载值。看不到 Secret。", {"name": {"type": "string"}, **_NS}, ["name"]),
]

_REQUESTS = {s["function"]["name"]: s["function"]["parameters"] for s in TOOL_SPECS}


def _argument_issue(spec, args):
    fields = spec["properties"]
    if not isinstance(args, dict) or args.keys() - fields.keys():
        return "arguments", "Use a JSON object containing only declared arguments"
    for key in spec["required"]:
        if key not in args:
            return key, f"Missing required argument {key}"
    for key, definition in fields.items():
        if key not in args:
            continue
        value = args[key]
        kind = definition["type"]
        if type(value) is not {"integer": int, "string": str, "boolean": bool}[kind]:
            return key, f"{key} must be a JSON {kind}"
        if "enum" in definition:
            if value.lower() not in definition["enum"]:
                return key, f"{key} must be one of {', '.join(definition['enum'])}"
        elif kind == "string" and (
            len(value) > 253 or not re.fullmatch(r"[a-z0-9][a-z0-9.-]*", value)
        ):
            return key, f"{key} must be a nonempty resource name or prefix"
    return None


__all__ = [
    "TOOL_SPECS",
    "BudgetExceeded",
    "ReadOnlyTools",
    "Trace",
    "summarize_configmap",
    "summarize_events",
    "summarize_pod",
    "summarize_service",
    "summarize_workload",
]
