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
    decision_log_time,
    holmes_io,
    log_arguments,
    log_claim_evidence,
    log_coverage,
    log_funnel,
    log_stages,
    query_review,
    tool_coach,
    tool_retry_context,
    trajectory,
    turn_replay,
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


def _peers(event, args, pages):
    for pos, other, state in pages:
        if pos["issued"] == event["issued"] or (args["namespace"], args["pod_name"]) != (
            other["namespace"],
            other["pod_name"],
        ):
            continue
        phase = "parallel"
        if pos["visible_from"] <= event["turn"]:
            phase = "earlier"
        elif pos["turn"] > event["turn"]:
            phase = "later"
        yield {**pos, "phase": phase, "state": state}, other


def _time_rows(view, pairs, pages, report):
    timeline = view.get("time_checks", ())
    visible = {e["issued"]: e["visible_from"] for e in timeline if e["stage"] == "reply"}
    for event in decision_log_time.actions(timeline):
        n = event["issued"]
        req, _ = pairs[n]
        sent = query_review._object(req["function"]["arguments"])
        # Identify the target even when the original request has no valid
        # time window. Compare actual fields, not a proposed replacement.
        params = decision_log_time._expanded(sent)
        require(log_stages._request_service(params))
        peers = []
        for row, actual in _peers(event, params, pages):
            row["changed"] = sorted(
                k
                for k in sent.keys() | actual.keys()
                if k not in sent or k not in actual or not holmes_io._same_json(sent[k], actual[k])
            )
            if row["state"] == "nonempty":
                _, reply = pairs[row["issued"]]
                state, body = turn_replay.visible_body(actual, reply, "fetch_pod_logs")
                require(state == "verified" and (counts := log_funnel.visible_totals(actual, body)))
                row.update(
                    shown=counts["shown"],
                    available=counts["available"],
                    multiple=counts["multiple_containers"],
                )
            peers.append(row)
        yield {
            "turn": event["turn"],
            "issued": n,
            "fields": event["fields"],
            "diagnostic_visible_from": visible.get(n),
            "peers": peers,
            "report": _claims(report, params, pages) if report else None,
        }


def _time_counts(records):
    counts = Counter()
    distinct, subsequent = set(), set()
    for name, item in records.items():
        if not (actions := item.get("time_actions")):
            continue
        counts["runs"] += 1
        for action in actions:
            counts["actions"] += 1
            evidence = action["report"]
            counts["readable"] += int(evidence is not None)
            counts["mention"] += int(bool(evidence and evidence["mentions"]))
            counts["narrow_denial"] += int(bool(evidence and evidence["narrow_log_denials"]))
            rows = [p for p in action["peers"] if p["state"] == "nonempty"]
            distinct.update((name, p["issued"]) for p in rows)
            counts["with_rows"] += int(bool(rows))
            for phase in ("earlier", "parallel", "later"):
                counts[f"{phase}_rows"] += int(any(p["phase"] == phase for p in rows))
            when = action["diagnostic_visible_from"]
            counts["with_diagnostic"] += int(when is not None)
            after = [p for p in rows if when is not None and p["turn"] >= when]
            subsequent.update((name, p["issued"]) for p in after)
            counts["rows_after_diagnostic"] += int(bool(after))
            # Retain every tied reply, even when another page was delivered first.
            earliest = min((p["visible_from"] for p in after), default=None)
            first = [p for p in after if p["visible_from"] == earliest]
            counts["first_rows_all_limited"] += int(
                bool(first) and all(p["shown"] < p["available"] for p in first)
            )
            counts["only_bad_fields_changed"] += int(
                any(set(p["changed"]) == set(action["fields"]) for p in after)
            )
    counts["distinct_pages_with_rows"] = len(distinct)
    counts["distinct_pages_after_diagnostic"] = len(subsequent)
    return dict(counts)


def inspect(history):
    view = decision_drift.locate(history, compacted=False)
    require(view and view["last"] == "answer")
    actions = [e for e in [*view["syntax"], *view["events"]] if e["issued"] is not None]
    pairs = {p["issued"]: (r, reply) for p, r, reply in tool_coach._arrivals(history, latest_only=False)}
    require(len(pairs) == view["calls"])
    answer = history[-1]["content"]
    report = trajectory.parse_report({"result": answer})
    pages = list(_log_index(history))
    rows = []
    for event in sorted(actions, key=lambda e: e["issued"]):
        n = event["issued"]
        req, _ = pairs[n]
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
        peers = [p for p, _ in _peers(event, args, pages)]
        entry["log"] = {"peers": peers, "report": _claims(report, args, pages) if report else None}
    result = {"submitted": view["turns"], "readable": bool(report), "actions": rows}
    if times := list(_time_rows(view, pairs, pages, report)):
        result["time_actions"] = times
    return result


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
    return {"counts": counts, "records": records, "time_counts": _time_counts(records)}


if __name__ == "__main__":
    try:
        print(json.dumps(collect(), allow_nan=False, sort_keys=True))
    except Exception:  # noqa: BLE001 - protect private histories
        sys.exit("Could not verify the local evidence index.")
