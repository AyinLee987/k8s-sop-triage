"""Audit full SOP replies in fixed learning histories. No claim about model adoption."""

from __future__ import annotations

import json
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import drift_followup, incident_drift, redecision
from triage import (
    decision_drift,
    decision_filters,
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


@dataclass(frozen=True, repr=False)
class _Log:
    case: int
    target: str
    pod: str
    turn: int
    visible_from: int
    issued: int
    first: bool
    exposure: str
    outcome: str


def _null_pair(req, reply, saved):
    """Require the literal pair in the request, exact echo and independently bound archive."""
    args = query_review._object(req["function"]["arguments"])
    if not args or args.get("filter") != "null" or args.get("exclude_filter") != "null":
        return None
    require(query_arguments.receipt_consistent(saved, req, reply))
    require(holmes_io._same_json(saved["result"].get("params"), args))
    issue, _ = tool_evidence.unpack(
        reply["content"], args, req["id"], "fetch_pod_logs", require_echo=True, exact_echo=True
    )
    require(issue is None)
    page = decision_filters._empty(args, reply)
    require(page and page["matched"] == page["excluded"])
    if not page["total"]:
        return "empty_source"
    return "all_removed" if page["matched"] else "no_match"


def _logs(case, history, archive, docs, events, actions, followups, pairs):
    # A phase is defined by the first identifiable log request for this service.
    # Concurrent siblings stay in the same phase regardless of reply ordering.
    flagged = {a["issued"]: a for a in actions}
    saved = {item["tool_call_id"]: item for item in archive}
    reads = {}
    first, controls, logs = {}, set(), []
    counts = Counter()
    for pos, req, reply in tool_coach._arrivals(history, latest_only=False):
        if req["function"]["name"] != "fetch_pod_logs":
            continue
        target = _target(req, docs, check_window=False)
        if not target:
            counts["unmapped"] += 1
            continue
        turn = pos["turn"]
        initial = first.setdefault(target, turn) == turn
        page = drift_followup._read(pos, req, reply)
        outcome = page.state if page else "unverified"
        if pos["issued"] in flagged:
            outcome = "flagged"
            if flagged[pos["issued"]]["kind"] == "empty_by_construction":
                pairs[_null_pair(req, reply, saved[req["id"]]) or "other_filter"] += 1
        elif outcome == "nonempty":
            controls.add(pos["issued"])
        counts[outcome] += 1
        if outcome in ("nonempty", "flagged"):
            require(page is not None)
            reads[pos["issued"]] = page
            status = timing(events.get(target, ()), turn)
            params = query_review._object(req["function"]["arguments"])
            logs.append(
                _Log(
                    case,
                    target,
                    params["pod_name"],
                    turn,
                    pos["visible_from"],
                    pos["issued"],
                    initial,
                    status,
                    outcome,
                )
            )
    if controls:
        incident_drift._receipts(history, archive, controls)
    followups.update(_followups(logs, flagged, reads))
    return logs, counts


def _followups(logs, flagged, reads):
    followups = Counter()
    first_pages = set()
    for row in logs:
        if row.outcome != "flagged" or row.exposure != "never":
            continue
        later = _after(row, logs)
        if not later:
            continue
        first = min(later, key=lambda r: (r.visible_from, r.issued))
        first_pages.add(first.issued)
        action = flagged[row.issued]
        peer = drift_followup._peer(action, reads[row.issued], reads[first.issued], set())
        require(peer["phase"] == "later" and peer["state"] == "nonempty")
        followups["later_nonempty_same_pod"] += 1
        followups["narrow"] += peer["relation"] in drift_followup._NARROW
        followups["source_" + action["kind"]] += 1
        test = peer["test"]
        followups[test] += 1
        if test == "include_only":
            params = reads[row.issued].args
            if params.get("filter") == params.get("exclude_filter") == "null":
                followups["both_literal_null"] += 1
                followups["both_literal_null_pages"] += len(later)
                if "hits" in peer:
                    followups["both_literal_null_checked"] += 1
                    followups["both_literal_null_first_hit"] += peer["hits"] > 0
        if "hits" in peer:
            followups[test + "_any"] += peer["hits"] > 0
            followups[test + "_all"] += peer["hits"] == peer["shown"]
    followups.update(later_histories=int(bool(first_pages)), later_distinct_pages=len(first_pages))
    return followups


def _after(row, logs):
    return [
        r
        for r in logs
        if r.outcome == "nonempty"
        and r.case == row.case
        and r.pod == row.pod
        and r.target == row.target
        and r.turn >= row.visible_from
        and r.exposure == "never"
    ]


def _comparison(logs):
    """Report overlap with other investigations, never count reused peers as independent trials."""
    controls = [r for r in logs if r.outcome == "nonempty"]
    stats = defaultdict(Counter)
    for row in logs:
        group = stats[row.outcome]
        group[row.exposure] += 1
        if row.outcome != "flagged":
            continue
        peers = [
            r for r in controls if r.case != row.case and r.target == row.target and r.first == row.first
        ]
        before = {r.case for r in peers if r.exposure == "before"}
        never = {r.case for r in peers if r.exposure == "never"}
        strata = stats["matched_" + row.exposure]
        strata["actions"] += 1
        strata["any_peer"] += bool(peers)
        strata["peer_before"] += bool(before)
        strata["peer_never"] += bool(never)
        strata["both_in_distinct_cases"] += bool(before and never and len(before | never) > 1)
    return dict(stats)


def collect():
    docs = library()
    counts = Counter()
    per_doc = {name: Counter() for name in docs}
    by_kind = defaultdict(Counter)
    logs, log_counts, followups, pairs = [], Counter(), Counter(), Counter()
    for case, (_, raw) in enumerate(redecision._records()):
        history = holmes_io.evidence_history(raw)
        archive = raw["tool_calls"]
        events = receipts(history, archive, docs)
        report = decision_drift.locate(history, compacted=False)
        require(report and report["last"] == "answer")
        actions = [a for a in decision_drift.verified_actions(report) if a["issued"] is not None]
        rows = incident_drift._bind(history, archive, actions)
        sample, totals = _logs(case, history, archive, docs, events, actions, followups, pairs)
        logs.extend(sample)
        log_counts.update(totals)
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
    return {
        "totals": counts,
        "histories_by_document": per_doc,
        "actions_by_kind": by_kind,
        "all_log_calls": log_counts,
        "log_comparison": _comparison(logs),
        "without_service_doc": followups,
        "contradictory_filters": pairs,
    }


if __name__ == "__main__":
    print(json.dumps(collect(), sort_keys=True, indent=2))
