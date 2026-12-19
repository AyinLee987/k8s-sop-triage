"""First tool-review capacity under a fixed old-log policy. Never render a shortened prompt here."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import drift_first_budget, redecision
from triage import decision_drift, drift_prompt
from triage.drift_review_logs import candidates
from triage.redecision import require

_CAP = 65536
_LOG = "fetch_pod_logs"
_CATEGORIES = (
    "initial",
    "prior_requests",
    "prior_logs",
    "prior_other",
    "latest_requests",
    "latest_logs",
    "latest_other",
)


def split(rows):
    """Count each original message once at a single completed boundary."""
    through, issued = drift_prompt._checked_history(rows)
    require(all(m["token_count"] > 0 for m in rows))
    selected = candidates(rows, issued)
    totals = Counter(dict.fromkeys(_CATEGORIES, 0))
    turn = 0
    for m in rows:
        turn += int(m["role"] == "assistant")
        group = "initial"
        if turn:
            require(m["role"] in ("assistant", "tool"))
            group = "latest_" if turn == through else "prior_"
            group += "requests" if m["role"] == "assistant" else "logs" if m["name"] == _LOG else "other"
        totals[group] += m["token_count"]
    size = sum(totals.values())
    removed = sum(rows[i]["token_count"] for i in selected.values())
    # Independently check every tied finding and its explicit prior references.
    actions = decision_drift._completed_actions(rows, through)
    refs = {n for item in actions for n in (item["issued"], *item.get("prior", ()))}
    require(refs <= set(issued.values()))
    intact = not refs.intersection(selected)
    totals.update(
        cases=1,
        tokens=size,
        actions=len(actions),
        cited=len(refs),
        retained=int(intact),
        pages=len(selected),
        replaceable=removed,
        # Impossible free deletion. Optimistic lower bounds, not deployable requests.
        drop_old_tools_floor=int(size - totals["prior_logs"] - totals["prior_other"] <= _CAP),
        drop_logs_floor=int(size - totals["prior_logs"] - totals["latest_logs"] <= _CAP),
    )
    for charge in (64, 256):
        estimate = size - removed + charge * len(selected)
        totals[f"tokens_{charge}"] = estimate
        totals[f"fits_{charge}"] = int(estimate <= _CAP)
        totals[f"fits_with_refs_{charge}"] = int(estimate <= _CAP and intact)
    return totals


def audit(history):
    case = drift_first_budget.measure(history)
    require(case is not None)
    if case.first is None:
        return None
    stops = [i for i, m in enumerate(history) if m["role"] == "assistant"]
    sizes = split(history[: stops[case.first]])
    require(sizes["tokens"] == case.start + sum(case.batches[: case.first]) and sizes["actions"] > 0)
    return sizes


def run():
    groups = {"large": Counter(), "within": Counter()}
    skipped = 0
    for _, history, _ in redecision.histories():
        totals = audit(history)
        if totals is None:
            skipped += 1
        else:
            groups["large" if totals["tokens"] > _CAP else "within"].update(totals)
    large, within = groups.values()
    require((large["cases"], within["cases"], skipped) == (7, 11, 6))
    require(large["tokens"] + within["tokens"] == 954527 and large["actions"] + within["actions"] == 21)
    return {"no_first": skipped, **groups}


if __name__ == "__main__":
    try:
        print(json.dumps(run(), sort_keys=True))
    except Exception:  # noqa: BLE001 - keep private records out of errors
        raise SystemExit("Could not verify log capacity accounting.") from None
