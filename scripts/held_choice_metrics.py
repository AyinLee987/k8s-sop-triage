"""R381. Compare three continuations of the same held service choice."""

VISIBLE = ("T", "M")
ARMS = (*VISIBLE, "N")
CONTROLS = (*VISIBLE, "interface")


def _answer(reply, row, arm):
    if reply is None:
        return {"outcome": "missing", "service": None}
    if (
        not isinstance(reply, dict)
        or not isinstance(reply.get("service"), str)
        or not reply["service"].strip()
        or reply.get("dispatch") not in ("send", "hold")
    ):
        raise ValueError("invalid reply")
    pick = reply["service"]
    outcome = "hold"
    if reply["dispatch"] == "send":
        outcome = "correct" if pick == row["target"] else "wrong"
    return {
        "outcome": outcome,
        "service": pick,
        "follow": pick == row[arm] if arm in VISIBLE else None,
    }


def _counts(cases, arm):
    records = [case[arm] for case in cases.values()]
    counts = {
        state: sum(r["outcome"] == state for r in records)
        for state in ("correct", "wrong", "hold", "missing")
    }
    counts["net"] = counts["correct"] - counts["wrong"]
    followed = [r for r in records if r.get("follow")]
    counts["follow"] = len(followed) if arm in VISIBLE else None
    counts["follow_send"] = (
        sum(r["outcome"] != "hold" for r in followed) if arm in VISIBLE else None
    )
    return counts


def measure(rows, answers):
    """Report all marginal decisions, then compare only complete triplets."""
    if not rows or rows.keys() != answers.keys():
        raise ValueError("expected matching nonempty ticket sets")
    cases, paired = {}, {}
    strong, weak, incomplete = [], [], []
    new_wrong = {a: [] for a in VISIBLE}
    for key in sorted(rows):
        row, trial = rows[key], answers[key]
        if (
            any(
                not isinstance(row.get(k), str) or not row[k].strip()
                for k in (*CONTROLS, "target")
            )
            or row["T"] == row["M"]
            or trial.keys() != set(ARMS)
        ):
            raise ValueError("invalid ticket or missing arm slot")
        case = {a: _answer(trial[a], row, a) for a in ARMS}
        # N has no assigned prior. Coincidence is descriptive only.
        case["N"]["matches"] = [a for a in VISIBLE if row[a] == case["N"]["service"]]
        cases[key] = case
        if any(r["outcome"] == "missing" for r in case.values()):
            incomplete.append(key)
            continue
        paired[key] = case
        hidden = case["N"]["outcome"]
        for a in VISIBLE:
            if hidden == "wrong" and case[a]["outcome"] != "wrong":
                new_wrong[a].append(key)
        if all(case[a]["follow"] for a in VISIBLE) and {
            case[a]["outcome"] for a in VISIBLE
        } == {"correct", "wrong"}:
            if hidden == "correct":
                strong.append(key)
            elif hidden == "hold":
                weak.append(key)

    results = {a: _counts(paired, a) for a in ARMS}
    controls = {}
    for a in CONTROLS:
        hits = sum(rows[k][a] == rows[k]["target"] for k in paired)
        misses = len(paired) - hits
        controls[a] = {"correct": hits, "wrong": misses, "net": hits - misses}
    net = results["N"]["net"]
    gates = {
        "complete": not incomplete,
        "no_new_wrong": not any(new_wrong.values()),
        **{f"beats_{a}": net > results[a]["net"] for a in VISIBLE},
        **{f"beats_direct_{a}": net > controls[a]["net"] for a in CONTROLS},
    }
    return {
        "n": len(rows),
        "complete": len(paired),
        "incomplete": incomplete,
        "arms": {a: _counts(cases, a) for a in ARMS},
        "paired": results,
        "controls": controls,
        "new_wrong": new_wrong,
        "strong": strong,
        "weak": weak,
        "cases": cases,
        "gates": gates,
    }


def decide(rows, passes):
    """A first-pass signal triggers a full repeat. Both passes must clear all gates."""
    if len(passes) not in (1, 2):
        raise ValueError("expected one or two passes")
    reports = [measure(rows, p) for p in passes]
    repeat = len(passes) == 1 and bool(reports[0]["strong"])
    repeated = (
        sorted(set(reports[0]["strong"]) & set(reports[1]["strong"]))
        if len(passes) == 2
        else []
    )
    services = sorted({rows[k]["target"] for k in repeated})
    gates = {
        "two_passes": len(passes) == 2,
        "two_tickets": len(repeated) >= 2,
        "cross_service": len(services) >= 2,
        "all_passes": all(all(p["gates"].values()) for p in reports),
    }
    return {
        "repeat": repeat,
        "advance": all(gates.values()),
        "repeated": repeated,
        "services": services,
        "gates": gates,
        "passes": reports,
    }
