"""Count possible joint interventions without disclosing or executing requests."""

from __future__ import annotations

import json
import sys
from collections import Counter
from itertools import combinations
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import incident_drift, redecision
from triage import decision_drift, holmes_io
from triage.redecision import require


def candidates(actions, requests):
    """Reported constraints may be related. Eligibility does not imply causal independence."""
    tools = [a for a in actions if a["issued"] is not None]
    require(len({a["issued"] for a in tools}) == len(tools))
    counts = Counter(
        investigations=1,
        flagged=int(bool(actions)),
        actions=len(actions),
        tools=len(tools),
        multiple_actions=int(len(actions) > 1),
        multiple_requests=int(len(tools) > 1),
        multiple_turns=int(len({a["turn"] for a in actions}) > 1),
        multiple_tool_turns=int(len({a["turn"] for a in tools}) > 1),
        parallel=int(len({a["turn"] for a in tools}) < len(tools)),
        repeated_request=int(len({requests[a["issued"]] for a in tools}) < len(tools)),
        repeated_kind=int(len({a["kind"] for a in tools}) < len(tools)),
        different_kinds=int(len({a["kind"] for a in tools}) > 1),
    )
    pairs = []
    for a, b in combinations(tools, 2):
        if a["turn"] != b["turn"]:
            continue
        counts["parallel_pairs"] += 1
        if any(
            x["verified_by"] != "draft" or x.get("prior") or x["verified_from"] != x["turn"] for x in (a, b)
        ):
            continue
        if requests[a["issued"]] == requests[b["issued"]]:
            continue
        pairs.append((a, b))
    counts["eligible_histories"] = int(bool(pairs))
    counts["eligible_actions"] = len({x["issued"] for pair in pairs for x in pair})
    counts["eligible_pairs"] = len(pairs)
    kinds = Counter(" + ".join(sorted(x["kind"] for x in pair)) for pair in pairs)
    return counts, kinds


def check(history, archive):
    report = decision_drift.locate(history, compacted=False)
    require(report and report["last"] == "answer")
    actions = decision_drift.verified_actions(report)
    ids = {a["issued"] for a in actions if a["issued"] is not None}
    required = ids.union(*(a.get("prior", ()) for a in actions))
    if required:
        incident_drift._receipts(history, archive, required)
    requests, _ = holmes_io.completed_tools(history)
    signatures = {}
    for n, req in enumerate(requests.values(), 1):
        if n in ids:
            fn = req["function"]
            require(type(fn["arguments"]) is str)
            signatures[n] = (fn["name"], fn["arguments"])
    ends = [i + 1 for i, m in enumerate(history) if m["role"] == "assistant"]
    for turn in sorted({a["turn"] for a in actions if a["verified_by"] == "draft"}):
        draft = decision_drift.pending(history[: ends[turn - 1]], compacted=False)
        require(draft and draft["turn"] == turn)
        seen = {
            (x["issued"], x["kind"])
            for x in decision_drift.verified_actions(draft)
            if x["turn"] == turn and x["verified_by"] == "draft"
        }
        expected = {
            (x["issued"], x["kind"]) for x in actions if x["turn"] == turn and x["verified_by"] == "draft"
        }
        require(seen == expected)
    return candidates(actions, signatures)


def collect():
    total, groups = Counter(), Counter()
    for _, history, archive in redecision.histories():
        counts, types = check(history, archive)
        total.update(counts)
        groups.update(types)
    require(total["investigations"] == 24 and total["actions"] == 41 and total["tools"] == 40)
    return {"counts": dict(total), "candidate_kinds": dict(groups)}


if __name__ == "__main__":
    print(json.dumps(collect(), sort_keys=True, indent=2))
