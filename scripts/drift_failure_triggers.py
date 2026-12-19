"""How many earliest verified tool problems would failure-only review reach?

Compare complete batches, not an arbitrary ordering of concurrent observations.
Revisiting every completed prefix at each error is an optimistic opportunity
bound. No model runs, grades or raw coordinates are reported.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import drift_error_scope, drift_error_timing, redecision
from triage import decision_drift, drift_self_review
from triage.redecision import require


def _compare(actions, errors, terminal):
    # _reconcile has independently replayed every decision boundary. In this
    # cohort a batch completes before a new choice, including the last answer.
    actions = [a for a in actions if a["issued"] is not None]
    require(all(e["turn"] + 1 == e["visible_from"] <= terminal for e in errors))
    require(
        all(
            a["turn"] + int(a["verified_by"] == "reply") == a["verified_from"]
            and a["verified_by"] in ("draft", "reply")
            and a["turn"] < terminal
            for a in actions
        )
    )
    for rows in (actions, errors):
        require(len({v["issued"] for v in rows}) == len(rows))
    origins = {a["issued"]: a["turn"] for a in actions}
    require(all(origins.get(e["issued"], e["turn"]) == e["turn"] for e in errors))
    failed = {e["issued"] for e in errors}
    arrivals = {e["visible_from"] for e in errors}
    earliest = min(arrivals, default=None)
    first_error = [e for e in errors if e["visible_from"] == earliest]
    first_turn = min(origins.values(), default=None)
    first = [a for a in actions if a["turn"] == first_turn]
    targets = {a["issued"] for a in first}
    signals = {e["issued"] for e in first_error}
    counts = Counter(
        runs=1,
        actions=len(actions),
        failures=len(errors),
        triggers=len(arrivals),
        with_error=int(bool(errors)),
        with_finding=int(bool(first)),
        first_actions=len(first),
        same_action=len(origins.keys() & failed),
        first_with_own_failure=len(targets & failed),
        first_in_first_failure=len(signals & targets),
        first_all_in_failure=int(bool(targets) and targets <= signals),
        failure_without_finding=len(failed - origins.keys()),
        denied_without_finding=sum(e["category"] == "denied" and e["issued"] not in origins for e in errors),
        first_failure_denied=sum(e["category"] == "denied" for e in first_error),
    )
    counts[drift_error_timing._first(first_error, first)] += 1
    for a in actions:
        if a["issued"] in failed:
            continue
        require(a["kind"] in drift_self_review._KINDS)
        counts["without_failure_" + a["kind"]] += 1
        if a["turn"] == first_turn:
            counts["first_without_failure_" + a["kind"]] += 1
    if not first:
        return counts

    # Before generating choice t, choice t itself is still unavailable. A
    # diagnostic from t-1 cannot trigger a retrospective check of draft t.
    complete = first_turn + 1
    known = max(a["verified_from"] for a in first)
    trigger = min((t for t in arrivals if t >= complete), default=None)
    if trigger is None:
        counts["only_earlier" if arrivals else "no_error"] += 1
        return counts
    counts["reachable"] += 1
    counts["at_completion" if trigger == complete else "later"] += 1
    counts["at_handoff"] += int(trigger == terminal)
    counts["later_at_handoff"] += int(trigger == terminal and trigger > complete)
    counts["lag_from_completion_" + str(trigger - complete)] += 1
    counts["lag_from_evidence_" + str(trigger - known)] += 1
    return counts


def audit(history, archive):
    report, scope = drift_error_scope._reconcile(history, archive)
    actions = decision_drift.verified_actions(report)
    errors = scope["errors"]
    return {
        "client": _compare(actions, [e for e in errors if e["layer"] == "client"], scope["decisions"]),
        "all": _compare(actions, errors, scope["decisions"]),
    }


def run():
    totals = {"client": Counter(), "all": Counter()}
    for _, history, archive in redecision.histories():
        for key, counts in audit(history, archive).items():
            totals[key].update(counts)
            totals[key].update(
                calls=len(archive),
                batches=sum(bool(m.get("tool_calls")) for m in history if m["role"] == "assistant"),
            )
    for key, t in totals.items():
        require((t["runs"], t["batches"], t["calls"]) == (24, 451, 898))
        require((t["with_finding"], t["first_actions"], t["actions"]) == (18, 21, 40))
        require((t["failures"], t["triggers"]) == ((14, 13) if key == "client" else (40, 37)))
        require(t["with_finding"] == t["reachable"] + t["only_earlier"] + t["no_error"])
        require(t["reachable"] == t["at_completion"] + t["later"])
        require(t["same_action"] + t["failure_without_finding"] == t["failures"])
        require(t["same_requests"] <= t["first_all_in_failure"] <= t["at_completion"])
        require(
            t["same_action"] + sum(v for k, v in t.items() if k.startswith("without_failure_"))
            == t["actions"]
        )
    return totals


if __name__ == "__main__":
    try:
        print(json.dumps(run(), sort_keys=True))
    except Exception:  # noqa: BLE001 - do not expose request or archive data
        raise SystemExit("Failure trigger comparison could not be verified.") from None
