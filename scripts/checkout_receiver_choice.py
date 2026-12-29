"""R166 offline checkout choices. Only summarize uses the intervention schedule.

The caller verifies probe identity, coverage and successful counts, then maps the
local catalog and checkout to D and L for each route. TPXQ are shared readings.
"""

from __future__ import annotations

from copy import deepcopy

from scripts.liveness_windows import natural

ORDER = "-LMTD-DTML-"
SHARED = "TPXQ"
DOWNSTREAM = "D" + SHARED
ALL = DOWNSTREAM + "L"
LIMIT_NS = 100_000_000
POLICIES = {
    "five_100": (DOWNSTREAM, "le"),
    "six_100": (ALL, "le"),
    "five_25": (DOWNSTREAM, "le25"),
    "six_25": (ALL, "le25"),
}


def _state(over, count):
    # For twelve orders these inclusive ratios give 10 and 2, respectively.
    if 5 * over >= 4 * count:
        return "slow"
    if 5 * over <= count:
        return "fast"
    return "undetermined"


def _pick(business, probes, candidates, bucket):
    slow, unknown = [], []
    for key in candidates:
        sample = probes[key]
        count = sample["count"]
        state = _state(count - sample[bucket], count)
        if state == "slow":
            slow.append(key)
        elif state == "undetermined":
            unknown.append(key)
    choose = business == "slow" and len(slow) == 1 and not unknown
    return {
        "choice": slow[0] if choose else None,
        "slow": slow,
        "undetermined": unknown,
    }


def judge(business: list[int], probes: dict[str, dict]) -> dict:
    """Decide from one route's observations without a stage, side or target."""
    if (
        type(business) is not list
        or len(business) != 12
        or not all(natural(ns) for ns in business)
    ):
        raise ValueError("expected twelve checkout durations in nanoseconds")
    if type(probes) is not dict or probes.keys() != set(ALL):
        raise ValueError("expected six route probes")
    for sample in probes.values():
        if (
            type(sample) is not dict
            or sample.keys() != {"count", "le", "le25"}
            or not all(natural(v) for v in sample.values())
            or sample["count"] < 4
            or not sample["le25"] <= sample["le"] <= sample["count"]
        ):
            raise ValueError("invalid checkout probe buckets")
    slow = sum(ns > LIMIT_NS for ns in business)
    state = _state(slow, len(business))
    return {
        "business": state,
        "slow": slow,
        "business_ns": business.copy(),
        "probes": deepcopy(probes),
        **{
            name: _pick(state, probes, candidates, bucket)
            for name, (candidates, bucket) in POLICIES.items()
        },
    }


def _verify(row):
    if type(row) is not dict or row.keys() != {"A", "B"}:
        raise ValueError("expected both checkout routes")
    for decision in row.values():
        if (
            type(decision) is not dict
            or type(decision.get("slow")) is not int
            or decision != judge(decision.get("business_ns"), decision.get("probes"))
        ):
            raise ValueError("inconsistent checkout decision")
    a, b = row["A"]["probes"], row["B"]["probes"]
    if any(a[key] != b[key] for key in SHARED):
        raise ValueError("different readings for a shared probe")


def _score(cases, policy):
    """Count route observations. Only slow business can trigger a report."""
    correct = wrong = multiple = unlocated = fast = undetermined = 0
    for target, decision in cases:
        result = decision[policy]
        if decision["business"] == "fast":
            fast += 1
        elif decision["business"] == "undetermined":
            undetermined += 1
        elif len(result["slow"]) > 1:
            multiple += 1
        elif result["choice"] is None:
            unlocated += 1
        elif result["choice"] == target:
            correct += 1
        else:
            wrong += 1
    return {
        "correct": correct,
        "wrong": wrong,
        "multiple": multiple,
        "unlocated": unlocated,
        "fast": fast,
        "undetermined": undetermined,
    }


def summarize(rows: list[dict]) -> dict:
    """Check every choice before unblinding. Keep all 22 route observations."""
    if type(rows) is not list or len(rows) != len(ORDER):
        raise ValueError("expected eleven checkout windows")
    for row in rows:
        _verify(row)

    # Two shared cart interventions each affect both routes. M is local L on B.
    truth = {"-": "--", "L": "L-", "M": "-L", "T": "TT", "D": "D-"}
    targets = {key: [] for key in "LDT-"}
    routes = {"A": [], "B": []}
    mismatches = []
    for stage, (row, code) in enumerate(zip(rows, ORDER, strict=True), 1):
        for side, target in zip("AB", truth[code], strict=True):
            decision = row[side]
            case = (target, decision)
            targets[target].append(case)
            routes[side].append(case)
            expected = "fast" if side == "A" and target == "-" else "slow"
            if decision["business"] != expected:
                mismatches.append(
                    {
                        "stage": stage,
                        "side": side,
                        "expected": expected,
                        "observed": decision["business"],
                    }
                )

    cases = routes["A"] + routes["B"]
    scores = {
        policy: {
            **_score(cases, policy),
            "by_target": {k: _score(v, policy) for k, v in targets.items()},
            "by_route": {k: _score(v, policy) for k, v in routes.items()},
        }
        for policy in POLICIES
    }
    primary = scores["six_25"]["by_target"]
    choice_ok = (
        primary["L"]["correct"] == 4
        and primary["D"]["correct"] == 2
        and primary["T"]["correct"] == 4
        and primary["-"]["wrong"] == primary["-"]["multiple"] == 0
    )
    return {
        **scores,
        "slow_windows": {
            s: sum(d["business"] == "slow" for _, d in items)
            for s, items in routes.items()
        },
        "business_mismatches": mismatches,
        "business_ok": not mismatches,
        "choice_ok": choice_ok,
        "passed": not mismatches and choice_ok,
    }
