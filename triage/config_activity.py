"""Bounded clock hints for the lab ConfigMap. No inference about running values."""

from __future__ import annotations

from triage.log_time import timestamp_ns


def _prefix_time(entries, created):
    """Admit one manager record scoped only to data.KEY_PREFIX.

    Managed fields describe ownership. Even a single-key record is not an audit
    log, and its time alone cannot prove a value change or a Pod's environment.
    """
    candidates = []
    for entry in entries:
        tree = entry.get("fieldsV1")
        if (
            entry.get("fieldsType") != "FieldsV1"
            or not isinstance(tree, dict)
            or entry.get("apiVersion") != "v1"
            or entry.get("subresource")
        ):
            return None
        data = tree.get("f:data", {})
        if not isinstance(data, dict):
            return None
        if "f:KEY_PREFIX" not in data:
            continue
        manager = entry.get("manager")
        if (
            tree != {"f:data": {"f:KEY_PREFIX": {}}}
            or entry.get("operation") != "Update"
            or not isinstance(manager, str)
            or not manager.strip()
        ):
            return None
        candidates.append(entry.get("time"))
    if len(candidates) != 1 or timestamp_ns(created) is None:
        return None
    moment = timestamp_ns(candidates[0])
    return candidates[0] if moment is not None and moment > timestamp_ns(created) else None


def clocks(meta):
    """Keep ownership activity separate from creation and unrelated manager updates."""
    entries = meta.get("managedFields")
    if not isinstance(entries, list) or not entries or not all(isinstance(e, dict) for e in entries):
        return None, None
    times = [e.get("time") for e in entries]
    if any(timestamp_ns(value) is None for value in times):
        return None, None
    activity = (
        _prefix_time(entries, meta.get("creationTimestamp")) if meta.get("name") == "app-config" else None
    )
    return max(times, key=timestamp_ns), activity
