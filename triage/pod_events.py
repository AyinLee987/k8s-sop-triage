"""Identify probe events without putting raw Pod UIDs or field paths in the model context."""

from __future__ import annotations

import hashlib
import re

from triage.log_time import timestamp_ns


def identity(meta):
    if "uid" not in meta:
        return {}
    raw = meta["uid"]
    if not isinstance(raw, str) or not raw.strip() or raw.strip() != raw:
        return {"instance": None}
    return {"instance": hashlib.sha256(raw.encode("utf-8")).hexdigest()}


def same_instance(pod, event):
    # Older summaries have no UID on either side. Never downgrade a one-sided or malformed ID.
    if "instance" not in pod and "instance" not in event:
        return True
    token = pod.get("instance")
    return (
        isinstance(token, str) and bool(re.fullmatch("[0-9a-f]{64}", token)) and token == event.get("instance")
    )


def api_fields(meta):
    if not str(meta.get("name")).startswith("api-"):
        return {}
    extra = identity(meta)
    owners = meta.get("ownerReferences")
    if (
        not isinstance(owners, list)
        or len(owners) != 1
        or not isinstance(owners[0], dict)
        or owners[0].get("controller") is not True
        or meta.get("deletionTimestamp") is not None
    ):
        extra["ambiguous_owner"] = True
    return extra


def api_event_fields(target):
    if target.get("kind") != "Pod" or not str(target.get("name")).startswith("api-"):
        return {}
    extra = identity(target)
    if (extra or "fieldPath" in target) and target.get("fieldPath") != "spec.containers{api}":
        extra["other_container"] = True
    return extra


def api_event(pod, row):
    """Bind the warning and any restart separately. Liveness may predate the current process."""
    created = timestamp_ns(pod.get("created"))
    stamp = timestamp_ns(row.get("time"))
    if (
        not str(pod.get("name")).startswith("api-")
        or pod.get("ambiguous_owner")
        or row.get("object") != f"Pod/{pod.get('name')}"
        or row.get("other_container")
        or not same_instance(pod, row)
        or created is None
        or stamp is None
        or stamp < created
    ):
        return False
    if str(row.get("message")).startswith("Readiness probe failed:"):
        containers = pod.get("containers")
        if not isinstance(containers, list) or len(containers) != 1 or not isinstance(containers[0], dict):
            return False
        started = timestamp_ns(containers[0].get("running_since"))
        return started is not None and created <= started <= stamp
    return True
