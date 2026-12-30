"""R287. Compare stable whole tickets with per-cause labels, never count votes as cases."""

from __future__ import annotations

from scripts import history_regrade as grade
from scripts.ticket_probe_audit import CASES, need

ARMS = ("original", "A", "B", "C")
# Frozen V4 order. In FL04 the network endpoint is the second, not the first cause.
TARGETS = {
    "FL04": (("frontend", "cpu", True), ("productcatalogservice", "network", False)),
    "FL09": (("productcatalogservice", "app", True),),
    "FL02": (("cartservice", "network", True),),
    "FL03": (("redis-cart", "network", False),),
    "FL01": (("currencyservice", "cpu", True),),
}
NETWORK = {"FL04": 1, "FL02": 0, "FL03": 0}
CONTROLS = ("FL09", "FL01")


def _validate(case, mark):
    need(type(mark) is dict and mark.keys() == {"causes", "extra", "success", "strict"})
    need(type(mark["extra"]) is int and mark["extra"] >= 0)
    causes = mark["causes"]
    need(type(causes) is list and len(causes) == len(TARGETS[case]))
    ok = strict = not mark["extra"]
    for entry, (_, _, decidable) in zip(causes, TARGETS[case], strict=True):
        need(type(entry) is list and len(entry) == 2)
        position, mechanism = entry
        need(position in ("对", "没定", "错"))
        need(mechanism in ("对", "没定", "如实未定", "错", "-"))
        need((position == "对") == (mechanism != "-"))
        certain = mechanism == "对"
        strict = strict and certain
        ok = ok and (certain or (not decidable and mechanism == "如实未定"))
    need(mark["success"] is ok and mark["strict"] is strict)


def _arm(case, arm, pairs):
    need(type(pairs) is list and len(pairs) == (1 if arm == "original" else 2))
    need(all(type(pair) is list and len(pair) == 2 for pair in pairs))
    rows = [r for pair in pairs for r in pair if r is not None]
    for r in rows:
        _validate(case, r)
    missing = 2 * len(pairs) - len(rows)

    def consensus(values):
        if missing:
            return "missing"
        labels = set(values)
        return labels.pop() if len(labels) == 1 else "split"

    return {
        "missing": missing,
        "v4": consensus("yes" if r["success"] else "no" for r in rows),
        "strict": consensus("yes" if r["strict"] else "no" for r in rows),
        "causes": {
            name: [consensus(r["causes"][i][j] for r in rows) for j in (0, 1)]
            for i, (name, _, _) in enumerate(TARGETS[case])
        },
    }


def _totals(cases, arm):
    answers = [cases[k][arm] for k in CASES]
    causes = [label for a in answers for label in a["causes"].values()]
    return {
        "missing": sum(a["missing"] for a in answers),
        "v4": sum(a["v4"] == "yes" for a in answers),
        "strict": sum(a["strict"] == "yes" for a in answers),
        "positions": sum(p == "对" for p, _ in causes),
        "mechanisms": sum(m == "对" for _, m in causes),
        "network_v4": sum(cases[k][arm]["v4"] == "yes" for k in NETWORK),
        "endpoints": sum(
            cases[k][arm]["causes"][TARGETS[k][i][0]][0] == "对"
            for k, i in NETWORK.items()
        ),
        "controls_without_stable_pass": [
            k for k in CONTROLS if cases[k][arm]["v4"] != "yes"
        ],
    }


def _compare(cases, totals, marks, before):
    """Count deltas retain incomplete cases. Only unanimous outcomes establish a reversal."""
    out = {
        key + "_delta": totals["C"][key] - totals[before][key]
        for key in ("v4", "strict", "network_v4", "endpoints")
    }
    out.update(
        rescue=[],
        harm=[],
        missing=[],
        split=[],
        endpoint_from_wrong=[],
        endpoint_from_unresolved=[],
        endpoint_only=[],
        position_loss=[],
        mechanism_loss=[],
    )
    for case in CASES:
        a, b = cases[case][before], cases[case]["C"]
        pair = a["v4"], b["v4"]
        if "missing" in pair:
            out["missing"].append(case)
        elif "split" in pair:
            out["split"].append(case)
        elif pair == ("no", "yes"):
            out["rescue"].append(case)
        elif pair == ("yes", "no"):
            out["harm"].append(case)
        for i, (service, _, _) in enumerate(TARGETS[case]):
            p, m = a["causes"][service]
            if (
                NETWORK.get(case) == i
                and p in ("错", "没定")
                and b["causes"][service][0] == "对"
            ):
                key = "endpoint_from_wrong" if p == "错" else "endpoint_from_unresolved"
                out[key].append(case)
                if b["v4"] == "no":
                    out["endpoint_only"].append(case)
            # A single observed regression requires inspection, even with missing peers.
            # A lost position leaves its mechanism ungraded. Neither proves a deletion.
            seen = [
                r["causes"][i]
                for pair in marks[case]["C"]
                for r in pair
                if r is not None
            ]
            if p == "对" and any(x != "对" for x, _ in seen):
                out["position_loss"].append([case, service])
            if m == "对" and any(x == "对" and y != "对" for x, y in seen):
                out["mechanism_loss"].append([case, service])
    out["network_unanimous_delta"] = sum(
        (key in out["rescue"]) - (key in out["harm"]) for key in NETWORK
    )
    return out


def summarize(marks):
    """Accept one original and two A/B/C drafts per case, with two labels or None slots each."""
    need(type(marks) is dict and marks.keys() == set(CASES))
    cases = {}
    for case in CASES:
        need(
            tuple(
                (r["object"]["name"], r["mechanism"], r["decidable"])
                for r in grade._truth(case)
            )
            == TARGETS[case]
        )
        by_arm = marks[case]
        need(type(by_arm) is dict and by_arm.keys() == set(ARMS))
        cases[case] = {arm: _arm(case, arm, by_arm[arm]) for arm in ARMS}
    totals = {arm: _totals(cases, arm) for arm in ARMS}
    return {
        "network": {k: TARGETS[k][i][0] for k, i in NETWORK.items()},
        "controls": list(CONTROLS),
        "totals": totals,
        "C_vs": {k: _compare(cases, totals, marks, k) for k in ("B", "A", "original")},
        "cases": cases,
    }
