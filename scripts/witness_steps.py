"""R339. Where did the service pick miss? Do not count a dispatch veto as localization."""

from collections import Counter

from scripts import witness_sessions as sessions

need = sessions.need
TRUE = ("neither", "first", "review", "both")
BITS = dict(
    zip(TRUE, ((False, False), (True, False), (False, True), (True, True)), strict=True)
)
EARLIEST = {"both": "first", "first": "first", "review": "review", "neither": "neither"}


def truth(row):
    names = [row[k] for k in ("first", "final", "target")]
    need(all(isinstance(v, str) and v.strip() for v in names))
    a, b, target = names
    return TRUE[int(a != target) + 2 * int(b != target)]


def score(cases, guesses):
    need(cases.keys() == guesses.keys() and cases)
    bins = {key: Counter() for key in TRUE}
    events = {
        k: []
        for k in (
            "exact",
            "earliest",
            "identified_error",
            "missed",
            "false_alarm",
            "moved",
            "unknown",
            "missing",
            "impossible",
            "wrong_released",
            "located_release",
            "earliest_release",
        )
    }
    bits = [Counter(), Counter()]
    for k in sorted(cases):
        row = cases[k]
        actual = truth(row)
        pick = guesses[k]
        need(pick is None or pick in sessions.STEPS)
        bins[actual][pick or "missing"] += 1
        error_sent = row["send"] and BITS[actual][1]
        if error_sent:
            events["wrong_released"].append(k)
        if pick is None or pick == "unknown":
            events[pick or "missing"].append(k)
            continue
        if row["first"] == row["final"] and pick in ("first", "review"):
            events["impossible"].append(k)
        for i, (bad, said) in enumerate(zip(BITS[actual], BITS[pick], strict=True)):
            bits[i][("tp" if said else "fn") if bad else ("fp" if said else "tn")] += 1
        if actual == pick:
            events["exact"].append(k)
            if error_sent:
                events["located_release"].append(k)
        if EARLIEST[actual] == EARLIEST[pick]:
            events["earliest"].append(k)
            if actual != "neither":
                events["identified_error"].append(k)
            if error_sent:
                events["earliest_release"].append(k)
        elif actual == "neither":
            events["false_alarm"].append(k)
        elif pick == "neither":
            events["missed"].append(k)
        else:
            events["moved"].append(k)
    n = len(cases)
    counts = {key: len(items) for key, items in events.items()}
    need(
        sum(
            counts[key]
            for key in (
                "earliest",
                "missed",
                "false_alarm",
                "moved",
                "unknown",
                "missing",
            )
        )
        == n
    )
    return {
        "n": n,
        "any_error": n - sum(bins["neither"].values()),
        **counts,
        "keys": events,
        "steps": {
            step: {name: b[name] for name in ("tp", "fn", "fp", "tn")}
            for step, b in zip(("first", "review"), bits, strict=True)
        },
        "confusion": {
            key: {z: b[z] for z in (*sessions.STEPS, "missing")}
            for key, b in bins.items()
        },
    }


def compare(cases, answers):
    need(cases.keys() == answers.keys() and cases)
    need(all(row.keys() == set(sessions.ARMS) for row in answers.values()))
    methods = {
        a: score(cases, {k: v[a] for k, v in answers.items()}) for a in sessions.ARMS
    }
    pairs = {}
    for arm in ("A", "G"):
        exact = {a: set(methods[a]["keys"]["exact"]) for a in (arm, "S")}
        paired = {
            k
            for k, row in answers.items()
            if row[arm] is not None and row["S"] is not None
        }
        gain = sorted((exact["S"] - exact[arm]) & paired)
        loss = sorted((exact[arm] - exact["S"]) & paired)
        pairs[arm] = {
            "gain": gain,
            "loss": loss,
            "net": len(gain) - len(loss),
            "unpaired": sorted(cases.keys() - paired),
        }
    return {
        "methods": methods,
        "pairs": pairs,
        "passed": all(v["net"] > 0 and not v["unpaired"] for v in pairs.values()),
    }
