"""R334. Summarize matched review cost and endpoint suggestions on archived dispatches."""

from collections import Counter

from scripts import dispatch_result as previous
from scripts import path_evidence as e
from scripts import path_workload as workload

b, p = e.b, e.p
h, need = p.h, p.need
DOC = b.source.DOC / "PATH_RESULTS.json"
DIGEST = "51f99ff3b4479a927e833f1c3574cdbfefbad0b2aa69142bda24e5e87aff1690"
DEV = frozenset({"q014", "q049", "q072"})


def transition(group, actual):
    def state(row):
        return row["dispatch"] + ("_right" if row["service"] == actual else "_wrong")

    before = group["first"]
    return {
        r: {
            "from": state(before),
            "to": state(group[r]),
            "changed": group[r]["service"] != before["service"],
        }
        for r in workload.ORIGINS
    }


def transitions(rows, truth):
    paths = {k: transition(group, truth[k]) for k, group in rows.items()}
    totals = Counter(
        (z["from"], z["to"], z["changed"])
        for steps in paths.values()
        for z in steps.values()
    )
    return {
        "counts": [[*k, v] for k, v in sorted(totals.items())],
        "sent_wrong": {
            k: [r for r, z in steps.items() if z["to"] == "send_wrong"]
            for k, steps in paths.items()
            if any(z["to"] == "send_wrong" for z in steps.values())
        },
    }


def suggestions(groups, rows, truth):
    """An adverse disagreement is a correct original that the suggestion would spoil."""
    details = {}
    for k, rec in groups.items():
        suggestion = rec["suggestion"]
        service = suggestion["service"]
        if not service:
            continue
        own = rows[k]
        sends = {
            r: own[r]["service"]
            for r in workload.ORIGINS
            if own[r]["dispatch"] == "send"
        }
        agrees = [r for r, v in sends.items() if v == service]
        gain = [r for r, v in sends.items() if v != truth[k] == service]
        harm = [r for r, v in sends.items() if v == truth[k] != service]
        other = [r for r, v in sends.items() if len({v, truth[k], service}) == 3]
        need(len(agrees) + len(gain) + len(harm) + len(other) == len(sends))
        details[k] = {
            **suggestion,
            "hit": service == truth[k],
            "agree": agrees,
            "could_fix": gain,
            "could_spoil": harm,
            "both_wrong_different": other,
        }

    def count(keys):
        sel = [details[k] for k in keys if k in details]
        return {
            "all": len(keys),
            "issued": len(sel),
            "hit": sum(r["hit"] for r in sel),
            "incorrect": [
                k for k in sorted(keys) if k in details and not details[k]["hit"]
            ],
            **{
                m: sum(len(r[m]) for r in sel)
                for m in ("agree", "could_fix", "could_spoil", "both_wrong_different")
            },
        }

    by_basis = {
        v: count({k for k, x in details.items() if x["basis"] == v})
        for v in ("shared", "opposite")
    }
    return {
        "all": count(set(groups)),
        "outside": count(set(groups) - DEV),
        "by_basis": by_basis,
        "details": details,
    }


def compare(groups, rows, truth, risks):
    signal = {k: e.endpoints(x) for k, x in groups.items()}
    return {
        "evidence": e.overview(groups),
        "cost": workload.compare(rows, truth, signal, risks),
        "advice": suggestions(groups, rows, truth),
    }


def archived():
    ref = previous.verified()
    rows = previous.a.verified()["rows"]
    labels = previous.a.truth()
    truth = {k: v["service"] for k, v in labels.items()}
    obj = h.get(previous.DOC)
    w = previous.b
    votes = previous.ratings(
        w.collect(w.verified(), obj["data"]["part"], rows, w.e.verified()["services"])
    )
    risks = {
        k: {r: {m: sum(v) for m, v in votes[k, r].items()} for r in workload.ORIGINS}
        for k in rows
    }
    return ref, rows, truth, risks


def decisions(t, u):
    c = t["methods"]["C"]
    checks = {
        "all_intercepted": t["wrong"] > 0 and c["remaining"] == 0,
        "fewer_delays": c["delayed"] < t["methods"]["B"]["delayed"],
        "better_than_text": all(
            c["caught"] > t["matched"][code]["expected"] for code in workload.RISKS
        ),
    }
    return {
        "review": checks,
        "advance_review": all(checks.values()),
        "advance_advice": u["outside"]["issued"] > 0 and not u["all"]["incorrect"],
    }


def build():
    groups = e.build()
    ref, rows, truth, risks = archived()
    outcomes = {m: compare(g, rows, truth, risks) for m, g in groups.items()}
    for arm in outcomes.values():
        for r, results in arm["cost"]["sources"].items():
            for m in ("A", "B"):
                prior = ref["score"]["sources"][r]["methods"][m]
                need(prior["selected"] == results["methods"]["risk" + m]["selected"])
    primary = outcomes["normalized"]
    return {
        "evidence": b.DIGEST,
        "pairs": p.DIGEST,
        "prior": previous.DIGEST,
        "decisions": decisions(primary["cost"]["total"], primary["advice"]),
        "transitions": transitions(rows, truth),
        "modes": outcomes,
    }


def verified():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST and h.encode(build()) == h.encode(obj))
    return obj


if __name__ == "__main__":
    doc = verified()
    print(h.encode(doc["transitions"]))
    for m, r in doc["modes"].items():
        x = r["cost"]["total"]
        print(m, x["send"], x["wrong"])
        for rule, counts in x["methods"].items():
            print(
                rule,
                counts["reviewed"],
                counts["caught"],
                counts["delayed"],
                counts["unique"],
                round(x["matched"][rule]["expected"], 3),
            )
        print("advice", h.encode(r["advice"]["all"]))
    print(h.encode(doc["decisions"]))
