"""Audit full SOP replies in fixed learning histories. No claim about model adoption."""

from __future__ import annotations

import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import incident_drift, redecision
from triage import (
    decision_drift,
    holmes_io,
    log_control,
    log_stages,
    query_arguments,
    query_review,
    tool_coach,
    tool_evidence,
)
from triage.redecision import digest, require

ROOT = Path(__file__).resolve().parents[1] / "holmes/skills/svc-sop-v0-metrics"
LIBRARY = "133c56979e10e56ea47ee20c5eff5b8b2eb1b399419aca4b5936a85341273f17"
# Constant boilerplate after the closing skill tag in this Holmes version.
NOTICE = "eb99a54b3fcb751ff2342457d607290d05dabbf2feb3f12ff149b0671f1050e0"


def library():
    docs = {}
    for path in sorted(ROOT.glob("boutique-*/SKILL.md")):
        start, header, body = path.read_text(encoding="utf8").split("---\n", 2)
        name = path.parent.name
        require(not start and header.splitlines()[0] == "name: " + name)
        docs[name] = body.strip()
    require(len(docs) == 12 and digest(docs) == LIBRARY)
    return docs


def _check(call, req, reply, params, expected):
    result = call["result"]
    if not query_arguments.receipt_consistent(call, req, reply) or result.get("params") != params:
        return "conflict"
    if result.get("status") != "success" or tool_evidence.result_problem(call, params, message=reply):
        return "not_success"
    issue, data = tool_evidence.unpack(
        reply.get("content"), params, req["id"], "fetch_skill", require_echo=True, exact_echo=True
    )
    saved = result.get("data")
    if issue or not isinstance(saved, str) or data != saved.replace("\r\n", "\n"):
        return "conflict"
    body, end, notice = data.strip().partition("</skill>")
    if not end or not body.startswith("<skill>") or digest(notice.strip()) != NOTICE:
        return "wrapper"
    return "full" if body[len("<skill>") :].strip() == expected else "body_mismatch"


def receipts(history, archive, docs):
    requests, _ = holmes_io.completed_tools(history)
    saved = {c["tool_call_id"]: c for c in archive}
    require(len(saved) == len(archive) and saved.keys() == requests.keys())
    events = defaultdict(list)
    for msg in history:
        if msg["role"] in ("system", "developer", "user"):
            text = msg["content"]
            require(isinstance(text, str))
            require(not any(body in text.replace("\r\n", "\n") for body in docs.values()))
    for pos, req, reply in tool_coach._arrivals(history, latest_only=False):
        if req["function"]["name"] != "fetch_skill":
            continue
        params = holmes_io.parse_object(req["function"]["arguments"])
        require(params.keys() == {"skill_id"} and params["skill_id"] in docs)
        name = params["skill_id"]
        status = _check(saved[req["id"]], req, reply, params, docs[name])
        events[name].append((pos["turn"], pos["visible_from"], status))
    return events


def timing(events, turn):
    """Use issue time, never verification time. A retry does not erase a previous full reply."""
    if any(ready <= turn and status == "full" for _, ready, status in events):
        return "before"
    if any(ready <= turn for _, ready, _ in events):
        return "unverified_before"
    if any(sent < turn for sent, _, _ in events):
        return "pending"
    if any(sent == turn for sent, _, _ in events):
        return "same_batch"
    return "later" if events else "never"


def _target(req, docs, *, check_window=True):
    if req["function"]["name"] != "fetch_pod_logs":
        return None
    params = query_review._object(req["function"]["arguments"])
    lookup = log_stages._scope if check_window else log_stages._request_service
    service = lookup(params) if params else None
    if (
        service
        and "boutique-" + service in docs
        and log_control._identified("boutique", params["pod_name"], service)
    ):
        return "boutique-" + service
    return None


def collect():
    docs = library()
    counts = Counter()
    per_doc = {name: Counter() for name in docs}
    by_kind = defaultdict(Counter)
    for _, raw in redecision._records():
        history = holmes_io.evidence_history(raw)
        archive = raw["tool_calls"]
        events = receipts(history, archive, docs)
        report = decision_drift.locate(history, compacted=False)
        require(report and report["last"] == "answer")
        actions = [a for a in decision_drift.verified_actions(report) if a["issued"] is not None]
        rows = incident_drift._bind(history, archive, actions)
        requests = list(holmes_io.completed_tools(history)[0].values())
        counts["histories"] += 1
        counts["actions"] += len(rows)
        counts["with_actions"] += bool(rows)
        for name, attempts in events.items():
            counts.update(status for _, _, status in attempts)
            per_doc[name]["requested"] += 1
            if any(status == "full" for _, _, status in attempts):
                per_doc[name]["complete"] += 1
                per_doc[name]["complete_with_actions"] += bool(rows)
        for name in docs:
            if rows:
                per_doc[name]["before_first"] += (
                    timing(events.get(name, ()), min(a["turn"] for a in rows)) == "before"
                )
        for row in rows:
            req = requests[row["issued"] - 1]
            stats = by_kind[row["kind"]]
            stats["actions"] += 1
            for label in ("triage-overview", "frontend"):
                state = timing(events.get("boutique-" + label, ()), row["turn"])
                stats[label + "_" + state] += 1
            if req["function"]["name"] == "fetch_pod_logs":
                target = _target(req, docs)
                state = timing(events.get(target, ()), row["turn"]) if target else "unmapped"
                stats["log_service_" + state] += 1
                counts["log_service_" + state] += 1
                source = _target(req, docs, check_window=False)
                require(not target or source == target)
                if source and not target:
                    counts["window_relaxed_extra_" + timing(events.get(source, ()), row["turn"])] += 1
    require(counts["histories"] == 24 and counts["actions"] == 40)
    return {"totals": counts, "histories_by_document": per_doc, "actions_by_kind": by_kind}


if __name__ == "__main__":
    print(json.dumps(collect(), sort_keys=True, indent=2))
