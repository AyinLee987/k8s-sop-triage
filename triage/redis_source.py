"""Categorize explicit Redis password declaration differences from a single namespace inventory.

No value, length, arbitrary reference, or equality result on private data is returned.
Absence of an observation is not evidence of matching credentials.
"""

from __future__ import annotations

import re

SOURCE_FIELD = "redis_password_difference"
_APPS = ("api", "worker")
_DNS = re.compile(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?")
_KEY = re.compile(r"[A-Za-z0-9._-]{1,253}")


def _source(spec, app):
    containers = spec.get("containers")
    if not isinstance(containers, list) or len(containers) != 1:
        return None
    container = containers[0]
    if not isinstance(container, dict) or container.get("name") != app:
        return None
    env = container.get("env")
    if not isinstance(env, list) or not all(
        isinstance(e, dict) and isinstance(e.get("name"), str) for e in env
    ):
        return None
    selected = [e for e in env if e["name"] == "REDIS_PASSWORD"]
    if len(selected) != 1:
        return None
    var = selected[0]
    if var.keys() == {"name", "value"} and isinstance(var["value"], str):
        return "direct"
    if var.keys() != {"name", "valueFrom"} or not isinstance(var["valueFrom"], dict):
        return None
    source = var["valueFrom"]
    if source.keys() != {"secretKeyRef"} or not isinstance(source["secretKeyRef"], dict):
        return None
    ref = source["secretKeyRef"]
    name, key = ref.get("name"), ref.get("key")
    if (
        ref.keys() - {"name", "key", "optional"}
        or ref.get("optional", False) is not False
        or not isinstance(name, str)
        or len(name) > 253
        or not all(_DNS.fullmatch(x) for x in name.split("."))
        or not isinstance(key, str)
        or not _KEY.fullmatch(key)
    ):
        return None
    return "redis_auth" if (name, key) == ("redis-auth", "password") else "other_reference"


def _belongs(pod, app):
    meta = pod["metadata"]
    owners = meta.get("ownerReferences")
    if (
        not isinstance(owners, list)
        or len(owners) != 1
        or not isinstance(owners[0], dict)
        or owners[0].get("kind") != "ReplicaSet"
        or owners[0].get("controller") is not True
        or owners[0].get("apiVersion", "apps/v1") != "apps/v1"
        or meta.get("deletionTimestamp")
        or pod.get("apiVersion", "v1") != "v1"
        or not isinstance(meta.get("labels"), dict)
        or meta["labels"].get("app") != app
    ):
        return False
    owner = owners[0].get("name")
    return (
        isinstance(owner, str)
        and re.fullmatch(app + "-[a-z0-9]+", owner)
        and re.fullmatch(owner + "-[a-z0-9]+", meta["name"])
    )


def differences(items, namespace):
    """Require an unambiguous app selector, controller and explicit declaration on both sides."""
    changes = {}
    if not namespace:
        return changes
    pods = [p for p in items if p["kind"] == "Pod"]
    names = [p["metadata"]["name"] for p in pods]
    if not all(isinstance(n, str) for n in names) or len(set(names)) != len(names):
        return changes
    for app in _APPS:
        deployments = [d for d in items if d["kind"] == "Deployment" and d["metadata"]["name"] == app]
        if len(deployments) != 1:
            continue
        row = deployments[0]
        try:
            if (
                row.get("apiVersion", "apps/v1") != "apps/v1"
                or row["metadata"].get("namespace") != namespace
                or row["metadata"].get("deletionTimestamp")
                or row["spec"]["selector"] != {"matchLabels": {"app": app}}
            ):
                continue
            template = row["spec"]["template"]
            if template.get("metadata", {}).get("labels", {"app": app}).get("app") != app:
                continue
            expected = _source(template["spec"], app)
            if not expected:
                continue
        except (AttributeError, KeyError, TypeError):
            continue
        for pod in pods:
            if pod["metadata"].get("namespace", namespace) != namespace or not _belongs(pod, app):
                continue
            if not isinstance(pod.get("spec"), dict):
                continue
            current = _source(pod["spec"], app)
            if current and expected != current:
                changes[pod["metadata"]["name"]] = {"pod": current, "template": expected}
    return changes
