"""Select a previous-log target from a narrow class of native Pod snapshots."""

import re

_LABEL = re.compile(r"[a-z0-9](?:[-a-z0-9]{0,61}[a-z0-9])?")
_ID = re.compile(r"containerd://[0-9a-f]{64}")
_IDENTITY = ("uid", "name", "namespace", "resourceVersion")


def _identity_ok(meta: dict) -> bool:
    for key in _IDENTITY:
        value = meta.get(key)
        if (
            type(value) is not str
            or not value
            or not value.isprintable()
            or " " in value
        ):
            return False
    return (
        meta.get("deletionTimestamp") is None
        and meta.get("deletionGracePeriodSeconds") is None
        and _LABEL.fullmatch(meta["namespace"]) is not None
        and len(meta["name"]) <= 253
        and all(_LABEL.fullmatch(part) for part in meta["name"].split("."))
    )


def _pair(rows: object) -> dict[str, dict] | None:
    if type(rows) is not list or len(rows) != 2:
        return None
    result = {}
    for row in rows:
        if type(row) is not dict:
            return None
        name = row.get("name")
        if type(name) is not str or not _LABEL.fullmatch(name) or name in result:
            return None
        result[name] = row
    return result


def _history_owner(statuses: dict[str, dict]) -> str | None:
    owner = None
    ids = []
    for name, row in statuses.items():
        state = row.get("state")
        count = row.get("restartCount")
        last = row.get("lastState")
        if (
            row.get("ready") is not True
            or row.get("started") is not True
            or type(state) is not dict
            or state.keys() != {"running"}
            or type(state["running"]) is not dict
            or type(count) is not int
            or not 0 <= count < 2**31
            or type(last) is not dict
        ):
            return None
        ids.append(row.get("containerID"))
        if count == 0:
            if last:
                return None
            continue
        if owner is not None or last.keys() != {"terminated"}:
            return None
        terminated = last["terminated"]
        if type(terminated) is not dict:
            return None
        if "exitCode" in terminated and type(terminated["exitCode"]) is not int:
            return None
        ids.append(terminated.get("containerID"))
        owner = name
    if not all(type(value) is str and _ID.fullmatch(value) for value in ids):
        return None
    return owner if len(set(ids)) == 3 else None


def select_owner(before: dict) -> str | None:
    """Choose the sole regular container with verifiable history, or abstain."""
    if (
        type(before) is not dict
        or before.get("kind") != "Pod"
        or before.get("apiVersion") != "v1"
    ):
        return None
    meta, spec, status = (before.get(key) for key in ("metadata", "spec", "status"))
    if not all(type(part) is dict for part in (meta, spec, status)):
        return None
    if not _identity_ok(meta) or status.get("phase") != "Running":
        return None
    for kind in ("init", "ephemeral"):
        if (
            spec.get(kind + "Containers", []) != []
            or status.get(kind + "ContainerStatuses", []) != []
        ):
            return None
    containers = _pair(spec.get("containers"))
    statuses = _pair(status.get("containerStatuses"))
    if not containers or not statuses or containers.keys() != statuses.keys():
        return None
    return _history_owner(statuses)


def stable_owner(before: dict, after: dict, chosen: str) -> bool:
    """Reject a changed observation. Matching snapshots cannot make a read atomic."""
    return (
        type(chosen) is str
        and select_owner(before) == chosen
        and select_owner(after) == chosen
        and all(before["metadata"][k] == after["metadata"][k] for k in _IDENTITY)
        and before["spec"]["containers"] == after["spec"]["containers"]
        and before["status"] == after["status"]
    )
