"""Offline protocol controls. The public self-reports here are manufactured, never model output."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import redecision
from triage import decision_drift, drift_self_review
from triage.redecision import require


def audit(history):
    full = decision_drift.locate(history, compacted=False)
    require(full and full["last"] == "answer")
    known = [v for v in decision_drift.verified_actions(full) if v["issued"] is not None]
    totals = Counter(runs=1)
    offset = 0
    for i, draft in enumerate(history):
        if draft["role"] != "assistant" or not (calls := draft.get("tool_calls")):
            continue
        totals["batches"] += 1
        turn = totals["batches"]
        rows = history[: i + 1 + len(calls)]
        order = {m["tool_call_id"]: k for k, m in enumerate(rows[i + 1 :], 1)}
        arrival = [order[c["id"]] for c in calls]
        require(sorted(arrival) == list(range(1, len(calls) + 1)))
        totals["reordered"] += int(arrival != sorted(arrival))
        expected = {v["issued"] - offset: (v["kind"], v["verified_by"]) for v in known if v["turn"] == turn}
        sent = [*rows, drift_self_review.question()]

        def submit(labels, rows=rows, sent=sent, turn=turn):
            claim = {"issues": [{"position": k, "kind": v} for k, v in labels.items()]}
            session = drift_self_review._begin(rows, sent)
            result = session["finish"](json.dumps(claim))
            require(result["state"] == "checked" and result["input"] == "question_only")
            require(result["through_turn"] == turn and session["finish"](None) is None)
            return result

        exact = {pos: kind for pos, (kind, _) in expected.items()}

        def project(items, offset=offset):
            return {v["issued"] - offset: (v["kind"], v["verified_by"]) for v in items}

        empty = submit({})
        require(project(empty["missed"]) == expected and not empty["matched"])
        if exact:
            totals["affected"] += 1
            right = submit(exact)
            require(project(right["matched"]) == expected and not right["unverified"])
            other = submit(dict.fromkeys(exact, "other"))
            require(project(other["position_only"]) == expected and not other["matched"])

            mistaken = {arrival[k - 1]: v for k, v in exact.items()}
            wrong = submit(mistaken)
            agreement = {k: v for k, v in expected.items() if mistaken.get(k) == v[0]}
            require(project(wrong["matched"]) == agreement)
            require({r["issued"] - offset for r in wrong["unverified"]} == mistaken.keys() - expected.keys())
            require({r["issued"] - offset for r in wrong["missed"]} == expected.keys() - mistaken.keys())
            require(
                {r["issued"] - offset for r in wrong["position_only"]}
                == (expected.keys() & mistaken.keys()) - agreement.keys()
            )
            totals.update(
                actions=len(exact),
                moved=sum(arrival[k - 1] != k for k in exact),
                affected_with_movement=int(any(arrival[k - 1] != k for k in exact)),
                arrival_exact=len(agreement),
                arrival_position_only=len(wrong["position_only"]),
                arrival_unverified=len(wrong["unverified"]),
                arrival_missed=len(wrong["missed"]),
                receipt_evidence=sum(v[1] == "reply" for v in expected.values()),
            )
        offset += len(calls)
    require(totals["actions"] == len(known))
    totals["tools"] = offset
    return totals


def run():
    total = Counter()
    for _, history, _ in redecision.histories():
        total.update(audit(history))
    require((total["runs"], total["batches"], total["tools"], total["actions"]) == (24, 451, 898, 40))
    return dict(total)


if __name__ == "__main__":
    try:
        print(json.dumps(run(), sort_keys=True))
    except Exception:  # noqa: BLE001 - never print source data or errors from private histories
        raise SystemExit("Self-review controls failed.") from None
