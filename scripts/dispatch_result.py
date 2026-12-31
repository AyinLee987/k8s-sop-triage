"""R333. Count delayed correct handoffs and intercepted mistakes without crediting repairs."""

from scripts import dispatch_batches as b
from scripts import dispatch_policy as policy
from scripts import dispatch_strata as strata
from scripts import enum_result as costs

a, h, need = b.a, b.h, b.need
DOC = a.s.DOC / "DISPATCH_RESULTS.json"
DIGEST = "a155b45345eaaf2eb60e35353fd5ab8a5ec62b0583d332ee7b90a1a6b43107ea"
EXAMPLES = {"q014", "q049", "q072"}


def ratings(ballots):
    return {
        key: {m: [v["score"] if v else None for v in items] for m, items in arm.items()}
        for key, arm in ballots.items()
    }


def readings(pairs):
    """Only certify literal spans, not the truth of the reader's interpretation."""
    overlap = quoted = same_other = score_twice = 0
    for pair in pairs:
        u, v = pair
        if not u or not v:
            continue
        score_twice += u["score"] is not None and v["score"] is not None
        left, right = u["span"], v["span"]
        if left and right:
            quoted += 1
            overlap += max(left[0], right[0]) < min(left[1], right[1])
        same_other += bool(u["other"]) and u["other"] == v["other"]
    return {
        "n": len(pairs),
        "score_twice": score_twice,
        "quoted_twice": quoted,
        "overlap": overlap,
        "alternate_twice": same_other,
        "missing_slots": sum(v is None for pair in pairs for v in pair),
        "bad_quote": sum(v["bad_quote"] for pair in pairs for v in pair if v),
        "bad_other": sum(v["bad_other"] for pair in pairs for v in pair if v),
    }


def describe(decisions, rows, ballots):
    totals = {}
    for stage, arms in (
        ("first", a.ORIGINS[:1]),
        ("later", a.ORIGINS[1:]),
        ("combined", a.ORIGINS),
    ):
        subset = {r: decisions["sources"][r] for r in arms}
        sent = [(k, r) for r in arms for k in rows if rows[k][r]["dispatch"] == "send"]
        wrong = {(k, r) for r, obj in subset.items() for k in obj["wrong_cases"]}
        groups = {}
        for m in decisions["totals"]:
            selected = {
                (k, r)
                for r, obj in subset.items()
                for k in obj["methods"][m]["selected"]
            }
            need(selected <= set(sent))
            n = len(selected)
            caught = selected & wrong
            passed = len(sent) - n
            remaining = len(wrong) - len(caught)
            groups[m] = {
                "reviewed": n,
                "caught": len(caught),
                "missed": remaining,
                "delayed": n - len(caught),
                "passed": passed,
                "passed_correct": passed - remaining,
                "wrong_tickets": len({k for k, _ in caught}),
                "expected": sum(
                    obj["methods"][m]["tie_expected"] for obj in subset.values()
                ),
            }
            if m in policy.MODELS:
                groups[m]["evidence"] = {
                    label: readings([ballots[key][m] for key in group])
                    for label, group in (
                        ("sent", sent),
                        ("wrong", wrong),
                        ("selected", selected),
                        ("caught", caught),
                    )
                }
        totals[stage] = {"sent": len(sent), "wrong": len(wrong), "methods": groups}
    return totals


def cases(decisions, rows, truth, votes):
    """Trace both error groups and the matched email case. No inferred reviewer intent."""
    failed = {k for s in decisions["stages"].values() for k in s["wrong_cases"]}
    result = {}
    for k in sorted(failed | EXAMPLES):
        if k not in rows:
            continue
        result[k] = {"target": truth[k]["service"], "stages": {}}
        for r in a.ORIGINS:
            item = rows[k][r]
            selected = decisions["sources"][r]["methods"]
            entry = {
                "service": item["service"],
                "dispatch": item["dispatch"],
                "wrong_send": k in decisions["sources"][r]["wrong_cases"],
                "risk": votes[k, r],
                "position": {
                    m: v["selected"].index(k) + 1 if k in v["selected"] else None
                    for m, v in selected.items()
                },
            }
            result[k]["stages"][r] = entry
    return result


def build(data):
    rows = a.verified()["rows"]
    services = b.e.verified()["services"]
    ballots = b.collect(b.verified(), data["part"], rows, services)
    votes = ratings(ballots)
    truth = a.truth()
    decisions = policy.score(rows, truth, votes=votes)
    need(not decisions["skip_models"])
    usage = {m: costs.effort(data, m) for m in policy.MODELS}
    return {
        "usage": usage,
        "score": decisions,
        "conditioned": {
            m: strata.within(rows, decisions["sources"], m) for m in policy.MODELS
        },
        "summary": describe(decisions, rows, ballots),
        "examples": cases(decisions, rows, truth, votes),
        "all_reads": {
            m: readings([v[m] for v in ballots.values()]) for m in policy.MODELS
        },
    }


def recover(root):
    data = b.read(root)
    return {"source": b.DIGEST, "data": data, "result": build(data)}


def verified():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST and obj["source"] == b.DIGEST)
    result = build(obj["data"])
    need(h.encode(result) == h.encode(obj["result"]))
    return result


if __name__ == "__main__":
    value = verified()
    for name, stage in value["summary"].items():
        print(name, stage["sent"], stage["wrong"])
        for method, row in stage["methods"].items():
            print(
                method,
                *(
                    row[k]
                    for k in (
                        "reviewed",
                        "caught",
                        "delayed",
                        "missed",
                        "wrong_tickets",
                    )
                ),
                round(row["expected"], 3),
            )
    print(h.encode(value["score"]["gate"]), value["score"]["advance"])
    print(h.encode(value["all_reads"]))
    print(h.encode(value["usage"]))
