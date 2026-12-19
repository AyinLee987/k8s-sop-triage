"""Frozen learning-set controls at the last completed batch. All self-reports are synthetic."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import drift_stream_replay, redecision
from triage import decision_drift, drift_prompt, drift_self_review
from triage.redecision import require


def audit(history):
    full = decision_drift.locate(history, compacted=False)
    require(full and full["last"] == "answer" and history[-1]["role"] == "assistant")
    # Only the outside control writer sees the terminal record. The checker
    # reconstructs the prior from the pre-handoff prefix, without the answer.
    rows = history[:-1]
    turn, issued = drift_prompt._checked_history(rows)
    prior = drift_prompt._first_prior(rows, turn)
    sent = [*rows, drift_self_review.first_question()]
    labels = drift_stream_replay.self_review_labels(rows, full)

    def submit(at, issues):
        session = drift_self_review._begin_first(rows, sent, prior, "offline")
        result = session["finish"](json.dumps({"turn": at, "issues": issues}), request_id="offline")
        require(result["through_turn"] == turn and result["first_turn"] == min(labels, default=None))
        require(session["finish"](None, request_id="offline") is None)
        return result

    total = Counter(runs=1, batches=turn, replies=len(issued), actions=sum(map(len, labels.values())))
    empty = submit(None, [])
    require(empty["state"] == "checked" and len(empty["missed"]) == len(empty["first_issued"]))
    if not labels:
        require(empty["exact_first"] is None)
        total["no_verified_tool_finding"] = 1
        return total
    require(empty["exact_first"] is False)
    first, latest = min(labels), max(labels)
    ties = labels[first]
    right = submit(first, ties)
    require(right["exact_first"] and len(right["paired_matches"]) == len(ties))
    recent = submit(latest, labels[latest])
    last = submit(turn, labels[turn]) if turn in labels else empty
    require(recent["exact_first"] is (first == latest) and last["exact_first"] is (first == turn))
    single = submit(first, ties[:1])
    require(single["exact_first"] is (len(ties) == 1) and len(single["missed"]) == len(ties) - 1)
    # Keep the reported request and kind intact. Assume (incorrectly) that
    # the reply has the same rank as the request.
    by_issue = submit(first, [{**x, "receipt": x["position"]} for x in ties])
    stay = sum(x["receipt"] == x["position"] for x in ties)
    require(len(by_issue["paired_matches"]) == stay and by_issue["exact_first"] is (stay == len(ties)))
    if turn > 1:
        shifted = submit(first % turn + 1, ties)
        require(shifted["state"] == "invalid" or shifted["exact_first"] is False)
        total["shifted"] += 1
        total["shifted_in_range"] += int(shifted["state"] == "checked")
    total.update(
        with_first=1,
        first_actions=len(ties),
        exact=int(right["exact_first"]),
        first_equals_latest=int(first == latest),
        first_before_latest=int(first < latest),
        latest_exact=int(recent["exact_first"]),
        last_exact=int(last["exact_first"]),
        last_no_finding=int(turn not in labels),
        last_later_finding=int(turn in labels and first < turn),
        first_tied=int(len(ties) > 1),
        single_exact=int(single["exact_first"]),
        assumed_order_exact=int(by_issue["exact_first"]),
        assumed_order_pairs=stay,
    )
    return total


def run():
    totals = Counter()
    for _, history, _ in redecision.histories():
        totals.update(audit(history))
    require((totals["runs"], totals["batches"], totals["replies"], totals["actions"]) == (24, 451, 898, 40))
    return dict(totals)


if __name__ == "__main__":
    try:
        print(json.dumps(run(), sort_keys=True))
    except Exception:  # noqa: BLE001 - keep private source data and exceptions out of the output
        raise SystemExit("First tool self-review controls failed.") from None
