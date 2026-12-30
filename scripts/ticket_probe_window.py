"""R287. Project node-local liveness counters; never persist the metrics exposition or Pod specs.

The caller binds the node UID and the sampling times. This one-replica lab
never aggregates across Pods. Full counter resets that catch up between reads
cannot be detected. The reviewer receives only compare() rows.
"""

from __future__ import annotations

import hashlib
import re
from collections import defaultdict

from scripts import catalog_live_probe as probe
from scripts.liveness_windows import natural
from triage.boutique import SERVICES

MODES = ("grpc", "httpGet", "tcpSocket", "exec")
FIELDS = ("success", "failed", "unknown")
LABEL = re.compile(r"[a-z0-9](?:[-a-z0-9]{0,61}[a-z0-9])?")


def _digest(value):
    if type(value) is not str or not value or value.strip() != value:
        raise ValueError("missing identity")
    return hashlib.sha256(value.encode()).hexdigest()


def _reason(error):
    # No raw exception text, thresholds or duration values in the control arm.
    reason = str(error)
    if reason in {"short", "failed", "unknown", "counter_reset", "lost_result"}:
        return reason
    if "marker" in reason:
        return "invalid_epoch"
    if reason == "unbound result":
        return "unbound_uid"
    if reason in {"missing required measurement", "missing page"}:
        return "missing_metrics"
    if reason.startswith("duplicate"):
        return "ambiguous_series"
    return "inconsistent_metrics"


def _capture(pod, container, statuses, node, page):
    cfg = container.get("livenessProbe")
    modes = [m for m in MODES if cfg and m in cfg]
    mode = "none" if cfg is None else modes[0] if len(modes) == 1 else "unsupported"
    row = {"mode": mode}
    meta = pod["metadata"]
    if pod["spec"].get("nodeName") != node:
        return {**row, "reason": "wrong_node"}
    if meta.get("deletionTimestamp"):
        return {**row, "reason": "terminating"}
    name = container["name"]
    matches = [x for x in statuses if x["name"] == name]
    if len(matches) != 1 or not natural(matches[0].get("restartCount")):
        return {**row, "reason": "unbound_container"}
    entry = matches[0]
    try:
        row.update(
            cid=_digest(entry.get("containerID")), restarts=entry["restartCount"]
        )
        pod_key = _digest(meta["name"])
        uid_key = _digest(meta.get("uid"))
    except ValueError:
        return {**row, "reason": "unbound_identity"}
    row.update(pod=pod_key, uid=uid_key)
    if mode not in MODES:
        return {**row, "reason": "no_probe" if mode == "none" else "unsupported_probe"}
    try:
        sample = probe.read(
            page,
            pod=meta["name"],
            container=name,
            uid=meta["uid"],
            namespace="boutique",
        )
    except ValueError as exc:
        return {**row, "reason": _reason(exc)}
    # Retain exact epoch, pseudonymous identities, and just the required counters.
    sample.update(pod=pod_key, uid=uid_key)
    return {**row, "sample": sample}


def snapshot(pods, page, node):
    """Use only one get-pods items list and one same-node /metrics/probes response."""
    result = {"node": _digest(node), "rows": []}
    if not pods:
        raise ValueError("empty inventory")
    for pod in pods:
        meta, spec = pod["metadata"], pod["spec"]
        service = meta["labels"]["app"]
        if (
            meta["namespace"] != "boutique"
            or service not in SERVICES
            or meta["name"].rsplit("-", 2)[0] != service
        ):
            raise ValueError("unbound deployment")
        status = pod.get("status", {})
        for key, where in (
            ("containers", "containerStatuses"),
            ("initContainers", "initContainerStatuses"),
        ):
            for c in spec.get(key, []):
                if key == "initContainers" and c.get("restartPolicy") != "Always":
                    continue
                if not LABEL.fullmatch(c["name"]):
                    raise ValueError("invalid container name")
                data = _capture(pod, c, status.get(where, []), node, page)
                result["rows"].append(
                    {"service": service, "container": c["name"], **data}
                )
    result["rows"].sort(key=lambda row: (row["service"], row["container"]))
    return result


def _interval(start, end, service, container, changed_node):
    current = (end or start)[0]
    row = {
        "service": service,
        "container": container,
        "mode": current["mode"],
        **dict.fromkeys((*FIELDS, "slow")),
    }
    if changed_node:
        return {**row, "status": "node_changed"}
    if not start or not end:
        return {**row, "status": "missing_start" if not start else "missing_end"}
    if len(start) != 1 or len(end) != 1:
        return {**row, "status": "multiple_containers"}
    a, b = start[0], end[0]
    if a["mode"] != b["mode"]:
        return {**row, "status": "probe_changed"}
    for record in (a, b):
        if "reason" in record:
            return {**row, "status": record["reason"]}
    for field, code in (
        ("pod", "pod_changed"),
        ("uid", "pod_changed"),
        ("restarts", "restart_changed"),
        ("cid", "container_changed"),
    ):
        if a[field] != b[field]:
            return {**row, "status": code}
    for record in (a, b):
        sample = record["sample"]
        if (
            any(sample[k] != record[k] for k in ("pod", "uid", "container"))
            or sample["namespace"] != "boutique"
        ):
            return {**row, "status": "unbound_identity"}
    if a["sample"]["epoch"] != b["sample"]["epoch"]:
        return {**row, "status": "epoch_changed"}
    result = probe.compare(a["sample"], b["sample"])
    row.update({k: result[k] for k in FIELDS})
    if result["valid"]:
        return {**row, "status": "ok", "slow": result["slow"]}
    return {**row, "status": _reason(result["reason"])}


def compare(start, end):
    """Both review arms get the same rows, except that B omits the slow field."""

    def index(snap):
        groups = defaultdict(list)
        for row in snap["rows"]:
            groups[row["service"], row["container"]].append(row)
        return groups

    a, b = index(start), index(end)
    return [
        _interval(a[k], b[k], *k, start["node"] != end["node"])
        for k in sorted(a.keys() | b.keys())
    ]
