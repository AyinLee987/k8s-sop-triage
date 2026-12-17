"""Bind Redis events to the observed StatefulSet pod before inferring a probe failure."""

from __future__ import annotations

import hashlib
import re

from triage import holmes_io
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


def auth_error(line, expected):
    """Validate the entire client log row before using its event type or timestamp."""
    if not isinstance(line, str) or len(line) > 8192:
        return None
    try:
        sample = holmes_io.parse_object(line)
        if (
            holmes_io._same_json(sample, sample)
            and sample.get("event", sample.get("phase")) == expected
            and sample.get("phase", expected) == expected
            and sample.get("error_type") == "AuthenticationError"
        ):
            return sample
    except (ValueError, RecursionError, OverflowError):
        pass
    return None


def current_container(pod, app, *, event=None):
    """Bind a client log or probe warning to a single running container."""
    containers = pod.get("containers")
    if (
        pod.get("app") != app
        or pod.get("phase") != "Running"
        or not isinstance(containers, list)
        or len(containers) != 1
        or not isinstance(containers[0], dict)
        or containers[0].get("name") != app
        or containers[0].get("waiting_reason")
        or type(containers[0].get("ready")) is not bool
        or pod.get("ready") is not containers[0]["ready"]
        or type(containers[0].get("restarts")) is not int
        or containers[0]["restarts"] < 0
    ):
        return False
    container = containers[0]
    if "running_since" not in container:
        # Short overviews omit start times. Without a clock a warning
        # cannot be placed relative to this process.
        return event is None and container["restarts"] == 0
    started = timestamp_ns(container["running_since"])
    created = timestamp_ns(pod.get("created"))
    if started is None or created is None or started < created:
        return False
    if event is None:
        return True
    stamp = timestamp_ns(event.get("time"))
    return stamp is not None and started <= stamp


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
        if _AUTH_MARKER.search(row["message"]):
            pod = choices[0]
            if (
                not readiness_auth(row)
                or pod.get("ready") is not False
                or not current_container(pod, "redis", event=row)
            ):
                continue
        kept.append(row)
    return {**receipt, "events": kept}


_AUTH_MARKER = re.compile(r"AUTH failed|WRONGPASS|NOAUTH|AuthenticationError|invalid password", re.IGNORECASE)
