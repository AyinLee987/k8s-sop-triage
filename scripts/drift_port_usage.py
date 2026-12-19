"""Where did nested EndpointSlice port fields go empty? An exposure check, not a claim classifier."""

from __future__ import annotations

import json
import re
from collections import Counter

from scripts import drift_followup, redecision
from triage import (
    decision_drift,
    endpoint_query,
    endpoint_repair,
    endpoint_retry,
    endpoint_scope,
    query_arguments,
    query_review,
    service_projection,
    tool_coach,
)
from triage.redecision import require

# Search public assistant text only. A port number or a mention does not establish reliance.
_TERM = re.compile(
    r"端口|通訊埠|(?<![a-z])(?:target|container|node|host|service|endpoint|backend|destination)?ports?(?![a-z])",
    re.IGNORECASE,
)


# Only cue co-occurrence within a punctuation-bounded fragment. Neither
# the subject of a claim nor its truth follows from these cues.
_CUES = {
    "slice": r"endpoint[\s_-]*slices?|端点切片|切片",
    "service": r"(?<![a-z])(?:service|svc)s?(?![a-z])|服务",
    "absence": r"未配置|没有|不存在|为空|无端口|未找到|缺失|缺少|空数组|找不到|(?<![a-z])(?:null|none|absent|missing|empty|no)(?![a-z])|\[\]",
    "match": r"匹配|一致|正常|正确|相同|相符|符合|对齐|(?<![a-z])(?:match(?:ed|es)?|correct|same|aligned|consistent)(?![a-z])",
    "check": r"建议|确认|核对|复查|检查|验证|查看|排查|check|verify|confirm|inspect",
}


def _fragments(message):
    body = message.get("content") or ""
    require(isinstance(body, str))
    text = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m[1], 16)), body)
    return [
        {key for key, pattern in _CUES.items() if re.search(pattern, fragment, re.IGNORECASE)}
        for fragment in re.split(r"[\r\n。；;，,]|\\n", text)
        if _TERM.search(fragment)
    ]


def _cues(fragments):
    found = set().union(*fragments)
    for kind in ("absence", "match", "check"):
        if any({"slice", kind} <= part for part in fragments):
            found.add("slice_" + kind)
    return sorted(found)


def _ports(pos, req, reply):
    n, t, v = pos["issued"], pos["turn"], pos["visible_from"]
    request = endpoint_retry._request(req, n, t)
    if not request or not request.shape or request.shape.port_access not in ("plain", "optional"):
        return None
    if not query_arguments._plain(req, reply):
        return None
    observed = endpoint_retry._observation(request, reply, v)
    if observed.get("issue") != "port_missing" or observed.get("inconsistent"):
        return None
    data, category = endpoint_retry._reply(request, reply)
    params = endpoint_retry._issue_params(request.params)
    require(
        category == "nonempty" and not endpoint_scope.pending_issue(params, request.shape, require_known=True)
    )
    projected = endpoint_query._slice_rows(request.shape, data, expr=params["jq_expr"])
    require(request.selection or len(projected) == data["total_items_processed"])
    row = {"call": n, "turn": t, "visible_from": v, "kind": "jq", "category": category}
    candidate = endpoint_repair._candidate(row, params, data)
    require(candidate and candidate.summary["issue"] == "port_missing")
    issue = endpoint_query._check(request.shape, data, category, expr=params["jq_expr"])
    return {
        **pos,
        "nested": issue["access"],
        "empty_members": issue["endpoint_rows"],
        "slices_showing_ports": issue["slices_with_ports"],
        "reusable": candidate.reconstructed is not None,
        "peers": [],
    }


def _service(pos, req, reply):
    """A visible Service mapping is not a port observation from the slice."""
    response = service_projection.visible_jq(req, reply)
    if not response:
        return None
    view = service_projection.summarize(*response)
    if not view:
        return None
    ports = service_projection.evidence(view)["ports"]
    return {**pos, "mapping": ports}


def audit(history, archive):
    decision_drift._prefix(history, False)
    choices = [m for m in history if m["role"] == "assistant"]
    require(not choices[-1].get("tool_calls"))
    readings, services = [], []
    cases = []
    for pos, req, reply in tool_coach._arrivals(history, latest_only=False):
        fn = req["function"]
        if fn["name"] not in query_review.TOOLS:
            continue
        params = query_review._object(fn["arguments"])
        if not params or not isinstance(params.get("kind"), str):
            continue
        if params["kind"].lower() == "services" and (mapping := _service(pos, req, reply)):
            services.append(mapping)
        if params["kind"].lower() != "endpointslices":
            continue
        readings.append((pos, params))
        if item := _ports(pos, req, reply):
            cases.append((item, params))
    entries = []
    for item, params in cases:
        for pos, q in readings:
            if item["issued"] == pos["issued"] or q.get("namespace") != params.get("namespace"):
                continue
            phase = (
                "earlier"
                if pos["visible_from"] <= item["turn"]
                else "later"
                if pos["turn"] >= item["visible_from"]
                else "parallel"
            )
            item["peers"].append(
                {
                    **pos,
                    "phase": phase,
                    "same_selectors": all(
                        params.get(k) == q.get(k) for k in ("field_selector", "label_selector")
                    ),
                }
            )
        item["mentions"] = [
            t for t, m in enumerate(choices, 1) if t >= item["visible_from"] and _fragments(m)
        ]
        entries.append(item)
    if entries:
        drift_followup.bind(history, archive, {"rows": entries}, [s["issued"] for s in services])
    fragments = _fragments(choices[-1])
    return {
        "rows": entries,
        "service_pages": services if entries else [],
        "terminal_mention": bool(fragments),
        "terminal_cues": _cues(fragments),
    }


def collect():
    counts = Counter()
    records = {}
    for label, h, a in redecision.histories():
        report = audit(h, a)
        rows = report["rows"]
        counts["runs"] += 1
        group = "exposed" if rows else "other"
        counts[group] += 1
        counts[group + "_terminal_mentions"] += int(report["terminal_mention"])
        counts.update(group + "_" + cue for cue in report["terminal_cues"])
        if rows:
            records[label] = report
            counts["runs_with_service_page"] += int(bool(report["service_pages"]))
            for state in ("partial", "matches"):
                counts["runs_with_" + state] += int(
                    any(p["mapping"].get(state) for p in report["service_pages"])
                )
        for entry in rows:
            counts.update(
                queries=1,
                members=entry["empty_members"],
                reusable=int(entry["reusable"]),
                later=int(any(p["phase"] == "later" for p in entry["peers"])),
                mentioned=int(bool(entry["mentions"])),
            )
            counts[entry["nested"]] += entry["empty_members"]
    return {"records": records, "counts": dict(counts)}


if __name__ == "__main__":
    try:
        print(json.dumps(collect(), allow_nan=False, sort_keys=True))
    except Exception:  # noqa: BLE001 - never emit raw source material
        raise SystemExit("Port usage comparison failed verification.") from None
