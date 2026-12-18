"""Local evidence gate for recovering a missed API Service selector mismatch.

Only keep a projection of raw reads. It must agree with both the bounded
inventory and the facts shown at the J3 decision. Never consult an answer key.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

from triage import endpoint_readiness, holmes_io
from triage.agents import sop_steps
from triage.schema import Diagnosis


def _require(condition):
    if not condition:
        raise ValueError("incomplete API routing evidence")


def _identifier(value):
    return isinstance(value, str) and bool(
        re.fullmatch(r"[a-zA-Z0-9](?:[.a-zA-Z0-9-]{0,120}[a-zA-Z0-9])?", value)
    )


def _meta(obj, kind, api, namespace):
    _require(obj["kind"] == kind and obj["apiVersion"] == api)
    meta = obj["metadata"]
    _require(meta["namespace"] == namespace and "deletionTimestamp" not in meta)
    _require(_identifier(meta["name"]) and _identifier(meta["uid"]))
    return meta


@dataclass(frozen=True)
class _Service:
    uid: str
    version: str
    app: str
    target: str | int


def _service(obj, ns):
    meta = _meta(obj, "Service", "v1", ns)
    _require(meta["name"] == "api" and _identifier(meta["resourceVersion"]))
    spec = obj["spec"]
    _require(spec["type"] == "ClusterIP" and spec.get("publishNotReadyAddresses", False) is False)
    selector = spec["selector"]
    app = selector["app"]
    _require(set(selector) == {"app"} and _identifier(app) and len(app) <= 63 and app != "api")
    _require(sop_steps.SERVICE_BASELINE.get("api") == ({"app": "api"}, "http"))
    [port] = spec["ports"]
    _require(
        port["name"] == "http"
        and type(port["port"]) is int
        and port["port"] == 80
        and port.get("protocol", "TCP") == "TCP"
    )
    target = port["targetPort"]
    _require(target == "http" or type(target) is int and target == 8000)
    return _Service(meta["uid"], meta["resourceVersion"], app, target)


def _api_container(spec):
    [container] = spec["containers"]
    _require(container["name"] == "api")
    [port] = container["ports"]
    _require(port["name"] == "http" and type(port["containerPort"]) is int and port["containerPort"] == 8000)
    _require(port.get("protocol", "TCP") == "TCP")


def _inventory(data, ns):
    _require(
        endpoint_readiness.complete_list(data, ns) and data["kind"] == "List" and data["apiVersion"] == "v1"
    )
    items = data["items"]
    [service] = [o for o in items if o["kind"] == "Service" and o["metadata"]["name"] == "api"]
    route = _service(service, ns)
    [dep] = [o for o in items if o["kind"] in ("Deployment", "StatefulSet") and o["metadata"]["name"] == "api"]
    _meta(dep, "Deployment", "apps/v1", ns)
    spec = dep["spec"]
    _require(
        spec["selector"] == {"matchLabels": {"app": "api"}}
        and spec["template"]["metadata"]["labels"]["app"] == "api"
    )
    _api_container(spec["template"]["spec"])
    n = spec["replicas"]
    _require(type(n) is int and n > 0)
    for field in ("readyReplicas", "updatedReplicas", "availableReplicas"):
        _require(type(dep["status"][field]) is int and dep["status"][field] == n)
    names = set()
    uids = set()
    api = []
    for pod in items:
        if pod["kind"] != "Pod":
            continue
        meta = _meta(pod, "Pod", "v1", ns)
        name = meta["name"]
        _require(name not in names and meta["uid"] not in uids)
        names.add(name)
        uids.add(meta["uid"])
        app = meta["labels"]["app"]
        _require(_identifier(app) and app != route.app)
        if app != "api":
            continue
        _api_container(pod["spec"])
        [owner] = meta["ownerReferences"]
        _require(owner["kind"] == "ReplicaSet" and owner["controller"] is True and _identifier(owner["name"]))
        _require(re.fullmatch(r"api-[a-z0-9]+", owner["name"]) and name.startswith(owner["name"] + "-"))
        status = pod["status"]
        [ready] = [c for c in status["conditions"] if c["type"] == "Ready"]
        _require(ready["status"] == "True" and status["phase"] == "Running")
        [container] = status["containerStatuses"]
        _require(container["name"] == "api" and container["ready"] is True and container["restartCount"] == 0)
        api.append(name)
    _require(len(api) == n)
    return route, tuple(sorted(api))


def _direct(svc, slices, ns):
    route = _service(svc, ns)
    _require(endpoint_readiness.ready_entries(slices, ns, "api", service_uid=route.uid) == [])
    _require(slices["kind"] in ("List", "EndpointSliceList") and "apiVersion" in slices)
    # Require a positive observation of an owned empty slice. A missing
    # controller, non-ready member or unowned list is not this observation.
    [item] = slices["items"]
    meta = _meta(item, "EndpointSlice", endpoint_readiness.API, ns)
    [owner] = meta["ownerReferences"]
    _require(owner["kind"] == "Service" and owner["apiVersion"] == "v1" and owner["controller"] is True)
    _require(owner["name"] == "api" and owner["uid"] == route.uid and item["endpoints"] == [])
    return route


def _visible(overview, baseline, route, pods):
    _require(not overview.get("omitted_fields") and not overview.get("truncated"))
    [service] = [o for o in overview["services"] if o["name"] == "api"]
    _require(
        service
        == {
            "name": "api",
            "type": "ClusterIP",
            "selector": {"app": route.app},
            "ports": [{"name": "http", "port": 80, "targetPort": route.target}],
        }
    )
    _require(
        tuple(sorted(p["name"] for p in overview["pods"] if p["app"] == "api" and p["ready"] is True)) == pods
    )
    _require(not baseline.get("service_unknowns") and baseline["worker_entry"]["state"] == "baseline")
    _require(baseline["app_config_diff"]["changed"] == {} and not baseline.get("config_timing"))
    redis = baseline["redis_spec"]
    _require(redis["cpu_low"] is False and redis["mount_mismatch"] is False)
    _require(redis["data_mount"] == redis["conf_dir"] == "/data" and redis["cpu_limit"])
    issues, gaps = sop_steps._service_check({**service, "ready_endpoints": []}, "api")
    _require(not gaps and len(issues) == 2 and issues == baseline["service_issues"])
    return issues


_INVALID = (ValueError, TypeError, KeyError, IndexError, AttributeError, RecursionError, OverflowError)


class Review:
    """One observation per read on a fresh tool instance. Never retain full object JSON."""

    def __init__(self, namespace):
        self.namespace = namespace
        self.inventory = None
        self.direct = None
        self.invalid = False

    def overview(self, data, ns):
        try:
            _require(ns == self.namespace and self.inventory is None)
            self.inventory = _inventory(data, ns)
        except _INVALID:
            self.invalid = True

    def service(self, svc, slices, ns):
        try:
            _require(ns == self.namespace and self.direct is None)
            self.direct = _direct(svc, slices, ns)
        except _INVALID:
            self.invalid = True

    def candidate(self, overview, baseline, gaps, summary):
        if self.invalid or gaps or self.inventory is None or self.direct is None:
            return None
        try:
            route, pods = self.inventory
            _require(route == self.direct and len(json.dumps(summary, ensure_ascii=False)) <= 12000)
            issues = _visible(overview, baseline, route, pods)
            return Diagnosis(
                "root_cause_found",
                "service_misconfigured",
                f"Service/api 选择器 app={route.app} 与当前清单中所有 Pod 的 app 标签都不匹配。"
                f"已就绪的 API Pod 使用 app=api。",
                {"kind": "Service", "name": "api", "namespace": self.namespace},
                [
                    *issues,
                    f"app=api，Ready=True，Pod 数量 {len(pods)}，例如 {pods[0]}",
                    "Service/api 所属 EndpointSlice 的 endpoints=[]",
                ],
                ["以上为本次读取的配置与端点状态，尚未验证实际请求及故障持续时间。"],
            )
        except _INVALID:
            return None


def unqualified_clear(data):
    if data == {"decision": "no_fault"}:
        return True
    return (
        not data.keys() - {"status", "cause_category", "cause", "object", "evidence", "unknowns"}
        and data.get("status") == "no_fault_found"
        and data.get("cause_category") == "no_fault"
        and data.get("cause", "") in ("", "未发现故障")
        and data.get("object") in (None, {})
        and data.get("evidence", []) == []
        and data.get("unknowns", []) == []
    )


def _consistent(reply, expected):
    if getattr(reply, "finish_reason", None) not in (None, expected):
        return False
    message = getattr(reply, "raw_message", None)
    if message == {}:
        return True  # Scripted adapters supply the already structured reply.
    _require(isinstance(message, dict) and message.get("role", "assistant") == "assistant")
    _require(message.get("refusal") in (None, "") and message.get("function_call") is None)
    _require(message.get("error") is None and message.get("finish_reason") in (None, expected))
    content = message.get("content")
    _require(content is None or isinstance(content, str))
    _require((content or "") == reply.content)
    if expected == "stop":
        return message.get("tool_calls") in (None, [])
    [tool] = message["tool_calls"]
    [parsed] = reply.tool_calls
    _require(tool.get("type", "function") == "function" and tool["id"] == parsed["id"])
    fn = tool["function"]
    _require(fn["name"] == parsed["name"] and isinstance(fn["arguments"], str) and len(fn["arguments"]) <= 3000)
    return holmes_io._same_json(holmes_io.parse_object(fn["arguments"]), parsed["arguments"])


def decision_kind(reply):
    try:
        if reply.tool_calls or not _consistent(reply, "stop") or len(reply.content) > 3000:
            return None
        data = holmes_io.parse_object(reply.content)
        if unqualified_clear(data):
            return "clear"
        if data in ({"decision": "investigate"}, {"decision": "investigate", "reason": ""}):
            return "investigate"
    except _INVALID:
        return None
    return None


def submitted_clear(reply):
    """Only an immediate, unambiguous submission can reuse the earlier evidence."""
    try:
        [call] = reply.tool_calls
        if reply.content or call["name"] != "submit_diagnosis" or not _consistent(reply, "tool_calls"):
            return False
        _require(
            set(call) == {"name", "id", "arguments"} and isinstance(call["id"], str) and call["id"].strip()
        )
        data = call["arguments"]
        return isinstance(data, dict) and "status" in data and unqualified_clear(data)
    except _INVALID:
        return False


# The evidence establishes a routing fault. It cannot tell us which route the
# reporter used. Match a complete, positive report instead of an API substring.
_ROUTE = re.compile(
    r"(?:requests (?:through|via) Service/api (?:fail|time out)"
    r"|Service/api requests (?:fail|time out)"
    r"|Service/api has no ready endpoints"
    r"|通过 *Service/api *的请求(?:失败|超时)"
    r"|服务 *Service/api *没有就绪端点"
    r"|Service/api *(?:请求(?:失败|超时)|没有就绪端点)"
    r"|访问 *Service/api *(?:连接失败|超时))[.。]?",
    re.IGNORECASE | re.ASCII,
)
_UNSPECIFIED = re.compile(
    r"API(?: requests (?:fail|time out)| *请求(?:失败|超时))[.。]?",
    re.IGNORECASE | re.ASCII,
)


def scoped(candidate, symptom):
    if candidate is None or not isinstance(symptom, str):
        return None
    report = symptom.strip()
    if _ROUTE.fullmatch(report):
        return candidate
    if _UNSPECIFIED.fullmatch(report):
        return Diagnosis(
            "undetermined",
            "other",
            "发现 Service/api 的选择器与 Pod 标签不匹配，暂时无法把它归为本次请求失败的原因。",
            evidence=list(candidate.evidence),
            unknowns=["请核对失败请求的目标地址和端口，确认它是否经过本命名空间的 Service/api。"],
        )
    return None


def mark(trace, diagnosis, path):
    event = "recover_api_selector" if diagnosis.status == "root_cause_found" else "check_api_route"
    trace.add(type="sop_step", name=event, reason=path)
    return event
