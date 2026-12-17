"""Bind Redis events to the observed StatefulSet pod before inferring a probe failure."""

from __future__ import annotations

import hashlib
import re

from triage.log_time import timestamp_ns

_AUTH = re.compile(
    r"Readiness probe failed: (AUTH failed|WRONGPASS|NOAUTH|AuthenticationError|invalid password)"
)
_POD = re.compile(r"redis-(?:0|[1-9][0-9]*)", re.ASCII)


def _identity(meta):
    if "uid" not in meta:
        return {}
    raw = meta["uid"]
    if not isinstance(raw, str) or not raw.strip() or raw.strip() != raw:
        return {"instance": None}
    return {"instance": hashlib.sha256(raw.encode("utf-8")).hexdigest()}


def pod_fields(meta):
    if not _POD.fullmatch(str(meta.get("name"))):
        return {}
    extra = _identity(meta)
    owners = meta.get("ownerReferences") or []
    if len(owners) != 1 or owners[0].get("controller", True) is not True:
        extra["ambiguous_owner"] = True
    return extra


def event_fields(target):
    if target.get("kind") != "Pod" or not _POD.fullmatch(str(target.get("name"))):
        return {}
    extra = _identity(target)
    if target.get("fieldPath", "") not in ("", "spec.containers{redis}"):
        extra["other_container"] = True
    return extra


def _same_instance(pod, event):
    # Some older summaries have no UID on either side. Use name + owner + time
    # there, never if only one side carries a UID or it is malformed.
    if "instance" not in pod and "instance" not in event:
        return True
    token = pod.get("instance")
    return (
        isinstance(token, str) and bool(re.fullmatch("[0-9a-f]{64}", token)) and token == event.get("instance")
    )


def _bound(pod, event):
    stamp = timestamp_ns(event.get("time"))
    created = timestamp_ns(pod.get("created"))
    return (
        isinstance(pod.get("name"), str)
        and _POD.fullmatch(pod["name"])
        and pod.get("owner") == "StatefulSet/redis"
        and not pod.get("ambiguous_owner")
        and not event.get("other_container")
        and _same_instance(pod, event)
        and stamp is not None
        and created is not None
        and stamp >= created
    )


def readiness_auth(event):
    return (
        event.get("type") == "Warning"
        and event.get("reason") == "Unhealthy"
        and isinstance(event.get("message"), str)
        and bool(_AUTH.fullmatch(event["message"]))
    )


def select(receipt, pods, workload, namespace):
    """Return a separate view. Never edit the cached full prefix response."""
    if (
        not isinstance(receipt, dict)
        or receipt.get("truncated")
        or "error" in receipt
        or not isinstance(receipt.get("events"), list)
        or not namespace
        or receipt.get("namespace") != namespace
        or workload.get("namespace") != namespace
        or workload.get("kind") != "StatefulSet"
        or workload.get("name") != "redis"
        or "error" in workload
        or workload.get("truncated")
    ):
        return {"error": "unverified_events"}
    kept = []
    for row in receipt["events"]:
        if not isinstance(row, dict) or not isinstance(row.get("message"), str):
            continue
        choices = [p for p in pods if row.get("object") == "Pod/" + str(p.get("name"))]
        if len(choices) != 1 or not _bound(choices[0], row):
            continue
        if _AUTH_MARKER.search(row["message"]) and not readiness_auth(row):
            continue
        kept.append(row)
    return {**receipt, "events": kept}


_AUTH_MARKER = re.compile(r"AUTH failed|WRONGPASS|NOAUTH|AuthenticationError|invalid password", re.IGNORECASE)
