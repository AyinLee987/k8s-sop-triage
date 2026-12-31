"""R403. Score the first 60-second registration separately from an intent to send."""

from collections import Counter

from scripts.early_ranking_score import MAIN
from scripts.source_disagreement_score import _pick


def _leaders(window):
    metric, trace = window["metric"], window["trace"][MAIN]
    x, y = metric["pick"], trace["pick"]
    combined = x
    if x and y and x != y:
        combined = _pick(metric, trace, "second") or x
    return {"metric": x, "trace": y, "combined": combined}


def score(first, labels, ranking):
    """Missing answers stay in the full denominator but never qualify as wrong picks."""
    if first.keys() != labels.keys() or first.keys() != ranking.keys():
        raise ValueError("R403 ticket sets differ")
    truth = {k: row["service"] for k, row in labels.items()}
    valid = {k for k, row in first.items() if row is not None}
    if not all(truth.values()) or any(
        not first[k]["service"] or first[k]["dispatch"] not in ("send", "hold")
        for k in valid
    ):
        raise ValueError("invalid label or first registration")
    hit = {k for k in valid if first[k]["service"] == truth[k]}
    send = {k for k in valid if first[k]["dispatch"] == "send"}
    hold = valid - send

    def group(keys):
        wrong = sorted(keys - hit)
        return {
            "n": len(keys),
            "hit": len(keys & hit),
            "wrong": wrong,
            "services": dict(Counter(truth[k] for k in wrong)),
            "faults": dict(Counter(labels[k]["fault"] for k in wrong)),
        }

    def eligible(summary):
        return len(summary["wrong"]) >= 5 and len(summary["services"]) >= 2

    def counts(field):
        out = {}
        for value in sorted({row[field] for row in labels.values()}):
            keys = {k for k, row in labels.items() if row[field] == value}
            out[value] = {
                "n": len(keys),
                "valid": len(keys & valid),
                "hit": len(keys & hit),
                "send": len(keys & send),
                "send_wrong": len((keys & send) - hit),
                "hold": len(keys & hold),
                "hold_wrong": len((keys & hold) - hit),
            }
        return out

    leaders = {k: _leaders(row["60"]) for k, row in ranking.items()}
    baselines = {}
    for name in ("metric", "trace", "combined"):
        correct = {k for k, row in leaders.items() if row[name] == truth[k]}
        # Wins and losses are from the model's side, on valid registrations only.
        baselines[name] = {
            "all_hit": len(correct),
            "valid_hit": len(correct & valid),
            "win": sorted(hit - correct),
            "loss": sorted((correct & valid) - hit),
            "unavailable": sorted(k for k, row in leaders.items() if not row[name]),
        }
    selected, willing = group(valid), group(send)
    return {
        "n": len(first),
        "valid": len(valid),
        "missing": sorted(first.keys() - valid),
        "all": selected,
        "send": willing,
        "hold": group(hold),
        "by_service": counts("service"),
        "by_fault": counts("fault"),
        "baselines": baselines,
        "advance": eligible(selected),
        "send_eligible": eligible(willing),
    }
