"""R290. Compare endpoint grades across six arms on the same five tickets.

A location label cannot establish what was asserted or which evidence supported it.
"""

from __future__ import annotations

from scripts import ticket_probe_score as probe
from scripts.ticket_probe_score import CASES, CONTROLS, NETWORK, TARGETS, need

ARMS = ("A", "A+", "B", "B+", "C", "C+")
# Candidate first. Within a comparison each pair is [baseline, candidate].
PAIRS = (("A+", "C"), ("C+", "B+"), ("A+", "A"), ("B+", "B"), ("C+", "C"), ("C", "B"))
ENDPOINTS = {k: TARGETS[k][i][0] for k, i in NETWORK.items()}


def _changes(pairs, hit):
    """Stable counts keep the full denominator, including split and missing tickets."""
    gained = [k for k, (a, b) in pairs.items() if a != hit and b == hit]
    lost = [k for k, (a, b) in pairs.items() if a == hit and b != hit]
    result = {
        "pairs": pairs,
        "delta": len(gained) - len(lost),
        "gained": gained,
        "lost": lost,
        "split": [k for k, p in pairs.items() if "split" in p and "missing" not in p],
        "missing": [k for k, p in pairs.items() if "missing" in p],
    }
    if hit == "对":
        for label, key in (("错", "wrong"), ("没定", "unresolved")):
            result["from_" + key] = [k for k in gained if pairs[k][0] == label]
            result["to_" + key] = [k for k in lost if pairs[k][1] == label]
    else:
        result["rescue"] = [k for k in gained if pairs[k][0] == "no"]
        result["harm"] = [k for k in lost if pairs[k][1] == "no"]
        result["controls_lost"] = [k for k in lost if k in CONTROLS]
    return result


def _compare(cases, marks, candidate, baseline):
    arms = (baseline, candidate)
    result = {
        key: _changes({k: [cases[k][arm][key] for arm in arms] for k in CASES}, "yes")
        for key in ("v4", "strict")
    }
    result["endpoints"] = _changes(
        {
            k: [cases[k][arm]["causes"][service][0] for arm in arms]
            for k, service in ENDPOINTS.items()
        },
        "对",
    )
    v4 = result["v4"]
    result["network_v4_delta"] = sum(
        (k in v4["gained"]) - (k in v4["lost"]) for k in NETWORK
    )
    cpu = [cases["FL04"][a]["causes"]["frontend"] for a in arms]
    result["frontend_cpu_stability_lost"] = cpu[0] == ["对", "对"] and cpu[1] != cpu[0]

    # Flag any observed regression even if a sibling vote is missing. Losing a
    # location leaves the mechanism ungraded, so it does not count twice.
    result["position_loss"] = []
    result["mechanism_loss"] = []
    for case in CASES:
        seen = [r for pair in marks[case][candidate] for r in pair if r is not None]
        for i, (service, _, _) in enumerate(TARGETS[case]):
            p, m = cases[case][baseline]["causes"][service]
            labels = [r["causes"][i] for r in seen]
            if p == "对" and any(x != "对" for x, _ in labels):
                result["position_loss"].append([case, service])
            if m == "对" and any(x == "对" and y != "对" for x, y in labels):
                result["mechanism_loss"].append([case, service])
    result["frontend_cpu_lost"] = cpu[0] == ["对", "对"] and any(
        ["FL04", "frontend"] in result[key]
        for key in ("position_loss", "mechanism_loss")
    )
    return result


def summarize(marks):
    """Accept two drafts per arm and two inspect() results or None per draft."""
    need(type(marks) is dict and marks.keys() == set(CASES))
    cases = {}
    for k in CASES:
        by_arm = marks[k]
        need(type(by_arm) is dict and by_arm.keys() == set(ARMS))
        cases[k] = {arm: probe._arm(k, arm, by_arm[arm]) for arm in ARMS}
    return {
        "network": ENDPOINTS.copy(),
        "controls": list(CONTROLS),
        "cases": cases,
        "totals": {arm: probe._totals(cases, arm) for arm in ARMS},
        "comparisons": {
            f"{candidate} vs {baseline}": _compare(cases, marks, candidate, baseline)
            for candidate, baseline in PAIRS
        },
        # Counts retain disagreement and missing slots. They cannot identify a claim.
        "control_extras": {
            k: {
                arm: [
                    [r["extra"] if r is not None else None for r in pair]
                    for pair in marks[k][arm]
                ]
                for arm in ARMS
            }
            for k in CONTROLS
        },
    }
