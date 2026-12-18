"""Offline screen for subsequent jq requests after a verified denial, never an error label."""

from __future__ import annotations

import json
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import redecision, tool_coach_replay
from triage import holmes_io, query_review, tool_followup, trajectory
from triage.redecision import require

_TOOL = "kubernetes_jq_query"


def _scope(params):
    return {k: v for k, v in params.items() if k != "jq_expr"}


def audit(history, archive):
    requests, replies = holmes_io.completed_tools(history)
    raw = {"messages": history, "tool_calls": archive, "result": history[-1]["content"]}
    issued = tool_coach_replay._requests(history, archive)
    jq = {slot: (n, t, p) for n, (slot, t, name, p) in enumerate(issued, 1) if name == _TOOL}
    checks = list(query_review._bound_queries(raw, trajectory.review(raw)))
    eligible = {
        i
        for i, c in enumerate(archive, 1)
        if c["tool_name"] in query_review.TOOLS and c["result"].get("status") == "success"
    }
    require(len(checks) == len(eligible) and {r["call"] for r, _ in checks} == eligible)
    verified = {}
    for row, pair in checks:
        slot = row["call"]
        if slot not in jq or not pair:
            continue
        n, t, params = jq[slot]
        require(holmes_io._same_json([t, params], [row["turn"], pair[0]]) and row["visible_from"] > t)
        if tool_followup._verified(raw, requests, replies, slot, params):
            verified[slot] = row["category"]
    denials = []
    for row, _ in checks:
        if row["category"] != "denied":
            continue
        slot = row["call"]
        n, t, params = jq[slot]
        since = row["visible_from"]
        item = {"issued": n, "archive": slot, "turn": t, "visible_from": since, "verified": slot in verified}
        denials.append(item)
        if not item["verified"]:
            continue
        # Screen all later requests independently of whether their results can be verified.
        later = [(s, i, u, p) for s, (i, u, p) in jq.items() if u >= since]
        known = [r for r in later if r[3] and isinstance(r[3].get("kind"), str) and r[3]["kind"].strip()]
        kind = [r for r in known if r[3]["kind"] == params["kind"]]
        same = [
            r
            for r in kind
            if holmes_io._same_json(_scope(params), _scope(r[3]))
            and isinstance(r[3].get("jq_expr"), str)
            and r[3]["jq_expr"].strip()
        ]
        item.update(
            parallel=sum(u == t and s != slot for s, (_, u, _) in jq.items()),
            later=len(later),
            unknown_kind=len(later) - len(known),
            same_kind=len(kind),
            next_batch=[],
        )
        # No intent can be inferred from a retry. Keep every tie and report later outcomes separately.
        for s, i, u, p in same:
            if u != same[0][2]:
                break
            item["next_batch"].append(
                {
                    "turn": u,
                    "issued": i,
                    "archive": s,
                    "changed_expression": p["jq_expr"] != params["jq_expr"],
                    "after": verified.get(s, "unknown"),
                }
            )
    return {
        "queries": len(checks),
        "jq_requests": len(jq),
        "denials": sorted(denials, key=lambda r: r["issued"]),
    }


def collect():
    runs = queries = jq = 0
    rows = []
    for run, history, archive in redecision.histories():
        data = audit(history, archive)
        runs += 1
        queries += data["queries"]
        jq += data["jq_requests"]
        rows.extend({"run": run, **r} for r in data["denials"])
    checked = [r for r in rows if r["verified"]]
    return {
        "runs": runs,
        "queries": queries,
        "jq_requests": jq,
        "denied": len(rows),
        "denied_runs": len({r["run"] for r in rows}),
        "verified": len(checked),
        "any_later_jq": sum(bool(r["later"]) for r in checked),
        "later_same_kind": sum(bool(r["same_kind"]) for r in checked),
        "later_exact_requests": len({(r["run"], e["issued"]) for r in checked for e in r["next_batch"]}),
        "rows": rows,
    }


if __name__ == "__main__":
    print(json.dumps(collect(), sort_keys=True, allow_nan=False))
