"""Offline, namespace-scoped projection of standard Boutique diagnostic resources.

Only the creation cutoff is enforced. Mutable fields reflect the observation at
collection time, not a reconstruction of their values at the cutoff. This is a
whitelist for the known lab workloads, not a generic Kubernetes secret detector.
"""

from __future__ import annotations

import re

from triage.log_time import timestamp_ns

_KINDS = {
    "pods": "Pod",
    "deployments": "Deployment",
    "replicasets": "ReplicaSet",
    "services": "Service",
    "endpoints": "Endpoints",
    "endpointslices": "EndpointSlice",
    "events": "Event",
}
_LABEL = re.compile(r"[a-z0-9](?:[-a-z0-9]{0,61}[a-z0-9])?")
_ADDR = re.compile(r"[A-Z][A-Z0-9_]*_ADDR")
_DENY = re.compile(
    r"PASSWORD|PASSWD|SECRET|TOKEN|PRIVATE.?KEY|CREDENTIAL|API.?KEY|AUTH", re.IGNORECASE
)
_VALUE = {
    "PORT": r"[0-9]{1,5}",
    "RELEASE_TAG": r"[a-zA-Z0-9][-a-zA-Z0-9_.]{0,62}",
    "USERS": r"[0-9]+",
    "RATE": r"[0-9]+",
    "ENABLE_PROFILER": r"[01]",
    "DISABLE_PROFILER": r"[01]",
    "PYTHONDONTWRITEBYTECODE": r"[01]",
}


def _environment(entries):
    retained = []
    for entry in entries:
        name = entry.get("name")
        value = entry.get("value")
        if (
            not isinstance(name, str)
            or not isinstance(value, str)
            or "valueFrom" in entry
            or _DENY.search(name)
        ):
            continue
        if _ADDR.fullmatch(name):
            host, _, port = value.rpartition(":")
            if not (
                len(host) <= 253
                and all(_LABEL.fullmatch(s) for s in host.split("."))
                and re.fullmatch(r"[0-9]{1,5}", port)
                and 0 < int(port) <= 65535
            ):
                continue
        elif name not in _VALUE or not re.fullmatch(_VALUE[name], value):
            continue
        retained.append({"name": name, "value": value})
    return retained


def _revision(obj):
    key = "deployment.kubernetes.io/revision"
    rev = obj.get(key)
    return {key: rev} if isinstance(rev, str) and re.fullmatch("[0-9]+", rev) else {}


def _fields(names):
    return dict.fromkeys(names.split(), None)


def _keep(value, schema):
    """None selects a scalar, tuples repeat a sub-schema, functions validate special fields."""
    if schema is None:
        if type(value) in (int, bool) or (
            isinstance(value, str)
            and len(value) <= 512
            and re.fullmatch(r"[a-zA-Z0-9._/@:+=\[\]{}-]*", value)
        ):
            return value
        raise ValueError("unexpected diagnostic scalar")
    if isinstance(schema, tuple):
        if not isinstance(value, list):
            raise TypeError("invalid diagnostic list")
        return [v for item in value if (v := _keep(item, schema[0])) != {}]
    if callable(schema):
        return schema(value)
    if not isinstance(value, dict):
        raise TypeError("invalid diagnostic object")
    result = {}
    for key, rule in schema.items():
        if value.get(key) is None:
            continue
        kept = _keep(value[key], rule)
        if kept != {} and kept != []:
            result[key] = kept
    return result


_LABELS = _fields(
    "app app.kubernetes.io/name pod-template-hash kubernetes.io/service-name endpointslice.kubernetes.io/managed-by"
)


def _ref(value):
    if value.get("kind") not in _KINDS.values():
        return {}
    return _keep(value, _fields("kind name namespace uid controller"))


_META = {
    **_fields("name namespace uid creationTimestamp deletionTimestamp generation"),
    "labels": _LABELS,
    "annotations": _revision,
    "ownerReferences": (_ref,),
}
_LIMITS = _fields("cpu memory ephemeral-storage")
_PROBE = {
    **_fields(
        "failureThreshold periodSeconds successThreshold timeoutSeconds initialDelaySeconds"
    ),
    "grpc": _fields("port service"),
    "httpGet": _fields("port scheme"),
    "tcpSocket": _fields("port"),
}
_CONTAINER = {
    **_fields("name image imagePullPolicy"),
    "ports": (_fields("name protocol containerPort"),),
    "resources": {"limits": _LIMITS, "requests": _LIMITS},
    "env": _environment,
    **dict.fromkeys(("readinessProbe", "livenessProbe", "startupProbe"), _PROBE),
}
_POD_SPEC = {
    **_fields("nodeName restartPolicy"),
    "containers": (_CONTAINER,),
    "initContainers": (_CONTAINER,),
}
_STATE = {
    "running": _fields("startedAt"),
    "waiting": _fields("reason"),
    "terminated": _fields("startedAt finishedAt signal reason exitCode"),
}
_RESULT = {
    **_fields("name image imageID started ready restartCount"),
    "state": _STATE,
    "lastState": _STATE,
}
_CONDITIONS = (_fields("type status reason lastTransitionTime lastUpdateTime"),)
_POD_STATUS = {
    **_fields("phase reason startTime podIP qosClass"),
    "conditions": _CONDITIONS,
    "containerStatuses": (_RESULT,),
    "initContainerStatuses": (_RESULT,),
}
_WORKLOAD = {
    "spec": {
        "selector": {"matchLabels": _LABELS},
        "replicas": None,
        "template": {"metadata": {"labels": _LABELS}, "spec": _POD_SPEC},
    },
    "status": {
        **_fields(
            "replicas readyReplicas updatedReplicas availableReplicas unavailableReplicas observedGeneration"
        ),
        "conditions": _CONDITIONS,
    },
}
_ENDPOINT = {**_fields("ip hostname nodeName"), "targetRef": _ref}
_PORTS = (_fields("name port protocol"),)
_TABLE = {
    "pods": {"spec": _POD_SPEC, "status": _POD_STATUS},
    "replicasets": _WORKLOAD,
    "deployments": _WORKLOAD,
    "services": {
        "spec": {
            **_fields("clusterIP type"),
            "selector": _LABELS,
            "ports": (_fields("name port targetPort protocol"),),
        }
    },
    "endpoints": {
        "subsets": (
            {
                "addresses": (_ENDPOINT,),
                "notReadyAddresses": (_ENDPOINT,),
                "ports": _PORTS,
            },
        )
    },
    "endpointslices": {
        "addressType": None,
        "ports": _PORTS,
        "endpoints": (
            {
                **_fields("hostname nodeName zone"),
                "addresses": (None,),
                "targetRef": _ref,
                "conditions": _fields("ready serving terminating"),
            },
        ),
    },
    "events": {
        **_fields("firstTimestamp lastTimestamp eventTime count type reason action"),
        "involvedObject": _ref,
        "regarding": _ref,
        "series": _fields("count lastObservedTime"),
    },
}


def project(kind: str, items: list[dict], namespace: str, cutoff: str) -> list[dict]:
    """Filter by creation time only after verifying type and scope, with no API access."""
    if (
        not isinstance(kind, str)
        or kind not in _KINDS
        or not isinstance(items, list)
        or not isinstance(namespace, str)
        or not _LABEL.fullmatch(namespace)
        or not isinstance(cutoff, str)
        or not re.fullmatch(r"[0-9-]{10}T[0-9:]{8}Z", cutoff)
        or (limit := timestamp_ns(cutoff)) is None
    ):
        raise ValueError("invalid projection scope")
    output = []
    for obj in items:
        meta = obj.get("metadata") if isinstance(obj, dict) else None
        if (
            not isinstance(meta, dict)
            or meta.get("namespace") != namespace
            or not isinstance(meta.get("name"), str)
            or not meta["name"]
            or obj.get("kind") != _KINDS[kind]
            or (created := timestamp_ns(meta.get("creationTimestamp"))) is None
        ):
            raise ValueError("resource outside expected scope or missing identity")
        if created > limit:
            continue
        if kind == "events":
            ref = obj.get("involvedObject") or obj.get("regarding") or {}
            if not isinstance(ref, dict) or ref.get("kind") not in _KINDS.values():
                continue
        try:
            data = _keep(
                obj,
                {"apiVersion": None, "kind": None, "metadata": _META, **_TABLE[kind]},
            )
            for key in ("involvedObject", "regarding"):
                if data.get(key, {}).get("namespace", namespace) != namespace:
                    raise ValueError("event target outside projection scope")
        except (AttributeError, TypeError) as exc:
            raise ValueError("malformed resource") from exc
        output.append(data)
    return output
