"""Which FL actions have a matching name or competing observations in the final draft?

Post hoc accounting only. No name match is a citation. No external model, grade,
corrected argument or raw identifier appears in the output.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import redecision
from triage import (
    decision_drift,
    log_arguments,
    log_claim_evidence,
    log_coverage,
    log_stages,
    query_review,
    tool_coach,
    tool_retry_context,
    trajectory,
)
from triage.redecision import require


def _log_index(history):
    for pos, request, reply in tool_coach._arrivals(history, latest_only=False):
        fn = request["function"]
        if fn["name"] != "fetch_pod_logs":
            continue
        args = query_review._object(fn["arguments"])
        if args is None or not log_stages._scope(args):
            continue
        state = tool_retry_context._response(request, reply, fn["name"], args)
        if state in ("nonempty", "empty"):
            yield pos, args, state


def _target(fn):
    if fn["name"] != "fetch_pod_logs":
        return None
    args = query_review._object(fn["arguments"])
    if args and log_stages._scope(args):
        return args
    # A single damaged filter can leave a verifiable target. Do not
    # treat the proposed replacement as having been executed.
    problem = log_arguments.diagnose(fn["arguments"])
    return problem.params if problem else None


def _claims(report, params, pages):
    service, pod = log_stages._request_service(params), params["pod_name"]
    pods = {p["pod_name"] for _, p, _ in pages if log_stages._request_service(p) == service}
    found = log_claim_evidence._claims(report, service, pods, pod)
    denials = []
    for i, item in enumerate(report.get("not_causes", ())):
        claim = log_coverage._claim(item)
        if claim and claim[0] == service and claim[1] in (None, pod):
            denials.append(f"not_causes.{i}")
    return {"mentions": found, "narrow_log_denials": denials}


def inspect(history):
    view = decision_drift.locate(history, compacted=False)
    require(view and view["last"] == "answer")
    actions = [e for e in [*view["syntax"], *view["events"]] if e["issued"] is not None]
    requests = {p["issued"]: r for p, r, _ in tool_coach._arrivals(history, latest_only=False)}
    require(len(requests) == view["calls"])
    answer = history[-1]["content"]
    report = trajectory.parse_report({"result": answer})
    pages = list(_log_index(history))
    rows = []
    for event in sorted(actions, key=lambda e: e["issued"]):
        n = event["issued"]
        req = requests[n]
        entry = {
            "issued": n,
            "turn": event["turn"],
            "kind": event["kind"],
            "id_literal": req["id"] in answer,
            "log": None,
        }
        rows.append(entry)
        if not (args := _target(req["function"])):
            continue
        peers = []
        for pos, other, state in pages:
            if pos["issued"] == n or (args["namespace"], args["pod_name"]) != (
                other["namespace"],
                other["pod_name"],
            ):
                continue
            phase = "parallel"
            if pos["visible_from"] <= event["turn"]:
                phase = "earlier"
            elif pos["turn"] > event["turn"]:
                phase = "later"
            peers.append({**pos, "phase": phase, "state": state})
        entry["log"] = {"peers": peers, "report": _claims(report, args, pages) if report else None}
    return {"submitted": view["turns"], "readable": bool(report), "actions": rows}


def collect():
    records = {}
    counts = Counter()
    for name, history, _ in redecision.histories():
        require(name not in records)
        item = inspect(history)
        records[name] = item
        counts["runs"] += 1
        if item["actions"]:
            counts["with_tool_issue"] += 1
            counts["readable_with_tool_issue"] += int(item["readable"])
        for action in item["actions"]:
            counts["actions"] += 1
            counts["id_literal"] += int(action["id_literal"])
            if not (log := action["log"]):
                continue
            counts["log_targets"] += 1
            counts["with_other_page"] += int(any(r["state"] == "nonempty" for r in log["peers"]))
            if log["report"]:
                counts["mention"] += int(bool(log["report"]["mentions"]))
                counts["log_words"] += int(any(r["mentions_logs"] for r in log["report"]["mentions"]))
                counts["denial"] += int(bool(log["report"]["narrow_log_denials"]))
    return {"counts": counts, "records": records}


if __name__ == "__main__":
    try:
        print(json.dumps(collect(), allow_nan=False, sort_keys=True))
    except Exception:  # noqa: BLE001 - protect private histories
        sys.exit("Could not verify the local evidence index.")
