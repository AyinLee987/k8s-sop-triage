"""Compare service mentions across a final report without merging different Kubernetes resources."""

from __future__ import annotations

import re
from collections import Counter

from triage import trajectory

_HEAD = re.compile(
    r"boutique/(?P<kind>service|deployment|statefulset|pod)/(?P<name>[a-z0-9-]+)"
    r"(?P<suffix>(?:[ \t]+|[（(]).*)?",
    re.ASCII | re.IGNORECASE,
)
_POD = re.compile(r"-[a-z0-9]{8,10}-[a-z0-9]{5}", re.ASCII)


def _head(obj, service, pods):
    """Resolve a leading resource reference only. Preserve the existence of any qualifying text."""
    if len(trajectory.object_services(obj)) != 1:
        return {"kind": "group"}, None
    unresolved = {"kind": "unresolved"}, None
    match = _HEAD.fullmatch(obj.strip())
    if not match or not obj.startswith("boutique/"):
        return unresolved
    kind, name = match["kind"].lower(), match["name"]
    if kind == "pod":
        if not name.startswith(service) or not _POD.fullmatch(name[len(service) :]) or name not in pods:
            return unresolved
    elif name != service:
        return unresolved
    return {"kind": kind, "qualified_text": bool(match["suffix"])}, (kind, name)


def _row(section, index, item, service, pods):
    info = trajectory._claim(section, index, item)
    head, key = _head(item["object"], service, pods)
    return {
        "id": info["id"],
        "mechanism": info["mechanism"],
        "role": info["role"],
        **head,
    }, key


def _relation(a, b):
    if not a or not b:
        return "unresolved"
    if a[0] != b[0]:
        return "different_kind"
    return "same_reference" if a == b else "different_name"


def inspect(raw):
    """One row per common service per root/exclusion pair. Never parse a rejected answer."""
    trace = trajectory.review(raw)
    if trace["state"] not in ("review", "no_flags") or not (report := trajectory.parse_report(raw)):
        return {"state": "abstain", "pairs": []}
    args, conflicts = {}, {}
    events = trajectory.observation_events(raw, log_args=args, conflicts=conflicts)
    if events is None:
        return {"state": "abstain", "pairs": []}
    pods = {
        p["pod_name"]
        for n, p in args.items()
        if n not in conflicts
        and events[n - 1]["status"] in ("success", "no_data")
        and p.get("namespace") == "boutique"
        and isinstance(p.get("pod_name"), str)
    }
    exclusions = {}
    for j, negative in enumerate(report.get("not_causes", [])):
        for name in trajectory.object_services(negative["object"]):
            exclusions.setdefault(name, []).append(_row("not_causes", j, negative, name, pods))
    rows = []
    for i, root in enumerate(report["root_causes"]):
        for name in trajectory.object_services(root["object"]):
            if name not in exclusions:
                continue
            left, a = _row("root_causes", i, root, name, pods)
            for right, b in exclusions[name]:
                rows.append(
                    {
                        "service": name,
                        "root": left,
                        "exclusion": right,
                        "relation": _relation(a, b),
                    }
                )
    return {"state": "ready", "pairs": rows}


def cohort(runs):
    pairs = [pair for view in runs.values() for pair in view["pairs"]]
    return {
        "runs": len(runs),
        "states": dict(sorted(Counter(view["state"] for view in runs.values()).items())),
        "with_overlap": sum(bool(view["pairs"]) for view in runs.values()),
        "pairs": len(pairs),
        "relations": dict(sorted(Counter(pair["relation"] for pair in pairs).items())),
        "root_mechanisms": dict(sorted(Counter(pair["root"]["mechanism"] for pair in pairs).items())),
    }
