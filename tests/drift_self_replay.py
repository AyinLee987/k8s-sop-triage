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


def _paired(rows, labels, refs):
    sent = [*rows, drift_self_review.question(with_receipts=True)]
    finish = drift_self_review._begin(rows, sent, with_receipts=True)["finish"]
    claims = [{"position": k, "kind": v, "receipt": refs[k]} for k, v in labels.items()]
    result = finish(json.dumps({"issues": claims}))
    require(result["state"] == "checked" and result["with_receipts"] is True)
    return result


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
            by_pos = dict(enumerate(arrival, 1))
            good = _paired(rows, exact, by_pos)
            # When a call is misnumbered as its own arrival index, keep
            # pointing to the original receipt. Then move both as a control.
            crossed = _paired(rows, mistaken, {k: k for k in mistaken})
            moved_both = _paired(rows, mistaken, by_pos)
            absent = _paired(rows, exact, dict.fromkeys(exact))
            require(good["paired_matches"] == sorted(offset + k for k in exact))
            require(not absent["paired_matches"] and absent["matched"] == good["matched"])
            unchanged = [offset + k for k in sorted(exact) if by_pos[k] == k]
            require(crossed["paired_matches"] == unchanged)
            require(moved_both["paired_matches"] == sorted(offset + k for k in agreement))
            totals.update(
                paired_correct=len(good["paired_matches"]),
                paired_crossed=len(crossed["paired_matches"]),
                paired_moved_both=len(moved_both["paired_matches"]),
                paired_missing=len(absent["paired_matches"]),
                detected_swaps=sum(c["receipt"] != c["expected_receipt"] for c in crossed["citations"]),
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
