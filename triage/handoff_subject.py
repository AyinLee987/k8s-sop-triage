"""Link terminal report positions to local log pages by explicit object scope only.

Association is a navigation aid, never a citation, causal finding or score.
"""

from __future__ import annotations

import re
from collections import defaultdict

from triage import log_control, log_handoff, trajectory
from triage.boutique import SERVICES

_HEAD = re.compile(
    r"(?:boutique/)?(?:(?P<kind>(?i:deployments?|service|statefulset|pod|deployment\+pod|pod\+deployment))/)?"
    r"(?P<name>[a-z0-9-]+)(?: *(?:\((?P<short>[^()（）\r\n]+)\)|（(?P<wide>[^()（）\r\n]+)）))?",
    re.ASCII,
)
_POD = re.compile(r"(?:boutique/)?(?:(?i:pod)(?:/| +))?([a-z0-9-]+)", re.ASCII)
_LOGS = re.compile(r"日志|\blogs?\b", re.IGNORECASE | re.ASCII)


def _replica(name, pod, known):
    return log_control._identified("boutique", pod, name) and (
        (name, pod) in known or re.fullmatch(re.escape(name) + r"-[a-z0-9]{8,10}-[a-z0-9]{5}", pod)
    )


def _scope(obj, known):
    if len(obj) > 512 or not (m := _HEAD.fullmatch(obj.strip(" "))):
        return None
    name, kind = m["name"], (m["kind"] or "").lower()
    note = m["short"] or m["wide"]
    if note is not None:
        # A qualifier may narrow a service to one replica. Do not discard
        # unidentified notes, conflicting identities or a second object.
        p = _POD.fullmatch(note.strip(" "))
        if not p or name not in SERVICES or kind == "pod" or p[1] == name:
            return None
        return (name, p[1]) if _replica(name, p[1], known) else None
    if name in SERVICES and "pod" not in kind:
        return name, None
    if kind not in ("", "pod"):
        return None
    if name in SERVICES:  # Explicit Pod/<service> is never a wildcard.
        return name, name
    matches = [s for s in SERVICES if _replica(s, name, known)]
    return (matches[0], name) if len(matches) == 1 else None


def _links(raw, pages, report):
    by_service, by_pod = defaultdict(list), defaultdict(list)
    for row in pages:
        if "service" not in row:
            continue
        service, n = row["service"], row["call"]
        pod = raw["tool_calls"][n - 1]["result"]["params"]["pod_name"]
        by_service[service].append(n)
        by_pod[service, pod].append(n)
    items = []
    for field, key in (("root_causes", "cause"), ("not_causes", "why")):
        for index, item in enumerate(report.get(field, [])):
            reason = item.get(key)
            link = {
                "id": f"{field}.{index}",
                "mentions_logs": isinstance(reason, str) and bool(_LOGS.search(reason)),
                "relation": "held",
                "calls": [],
            }
            if scope := _scope(item["object"], by_pod):
                service, pod = scope
                calls = by_pod.get(scope, ()) if pod else by_service[service]
                link.update(relation="pod" if pod else "service", service=service, calls=list(calls))
            items.append(link)
    return items


def inspect(raw):
    """Reverify both sides in one source. Unreadable reports cannot supply subjects."""
    try:
        trace = trajectory.review(raw)
        if not (note := log_handoff.inspect(raw, trace)):
            return None
        pages = note["rows"]
        claims = None
        if trace["state"] in ("review", "no_flags") and (report := trajectory.parse_report(raw)):
            claims = _links(raw, pages, report)
        return {"pages": pages, "claims": claims}
    except (ValueError, TypeError, KeyError, AttributeError, IndexError, RecursionError, OverflowError):
        return None
