"""R330. Score paired order assignments, blind readings and the frozen repair queue."""

import re
from collections import Counter

from scripts import option_compare as compare
from scripts import option_feedback as f
from scripts import priority_review_score as cost
from scripts import queue_score

p, h, need, s, score = f.p, f.h, f.need, f.s, f.score
DOC = s.DOC / "OPTION_RESULTS.json"
DIGEST = "5de699106120522b59a4e01512a06bf95c36cf715dec4ba2f35c4700710d9f86"


def check_record(row, services):
    if row is None:
        return
    need(row["service"] in services and row["dispatch"] in ("send", "hold"))
    need(re.fullmatch("[0-9a-f]{64}", row["sha"]))
    need(type(row["mention"]) is bool and type(row["order"]) is bool)
    name = row["claim"]
    if name is None:
        need(row["span"] is None)
    else:
        need(name in services and name != row["service"] and row["mention"])
        start, end = row["span"]
        need(
            type(start) is int
            and type(end) is int
            and 0 <= start < end
            and end - start == len(name)
        )


def unpack(plan, part, services):
    need(
        h.encode(plan["jobs"]) == h.encode(part["jobs"])
        and plan["seal"] == part["seal"]
    )
    need(plan["jobs"] == f.jobs(plan["selection"]))
    fixes = {tuple(key): {} for key in plan["selection"]}
    for (k, origin, arm), row in f.marks(part):
        check_record(row, services)
        fixes[k, origin][arm] = row
    need(all(set(out) == set(score.REVIEWS) for out in fixes.values()))
    return fixes


def classify(record):
    if record is None:
        return "missing_answer"
    a, b = record["votes"]
    if a is None or b is None:
        return "missing_vote"
    if a != b:
        return "split"
    if a and record["claim"]:
        return "both" if a == record["claim"] else "different"
    if a:
        return "readers_only"
    return "rule_only" if record["claim"] else "neither"


def exceptions(rows, truth, fixes):
    """Describe flagged answers separately from their first registration, without prose."""
    details = []
    for k, group in sorted(rows.items()):
        for origin, row in group.items():
            state = classify(row)
            if state == "neither" and not row["mention"]:
                continue
            target = truth[k]["service"]
            parent = group["first"] if origin != "first" else None
            reviews = fixes.get((k, origin))
            details.append(
                {
                    "case": k,
                    "origin": origin,
                    "known": k in score.KNOWN,
                    "target": target,
                    "agreement": state,
                    "initial_claim": parent and parent["claim"],
                    "service": row and row["service"],
                    "dispatch": row and row["dispatch"],
                    "mention": row and row["mention"],
                    "claim": row and row["claim"],
                    "votes": row and row["votes"],
                    "eligible": bool(score.eligible(row)),
                    "review": {
                        arm: reply
                        and {
                            field: reply[field]
                            for field in ("service", "dispatch", "mention", "claim")
                        }
                        for arm, reply in reviews.items()
                    }
                    if reviews is not None
                    else None,
                }
            )
    return details


def build(part):
    src = p.verified()
    plan, rows = f.verified()
    services = next(iter(s.inputs().values()))["services"]
    for group in rows.values():
        for record in group.values():
            check_record(record, services)
    fixes = unpack(plan, part, services)
    queue_score.verified()
    previous = h.get(queue_score.DOC)
    audit = compare.audit(src, s.verified(), previous)
    truth = previous["truth"]
    need(h.digest(truth) == h.get(s.PAGES)["truth_digest"])
    return {
        "audit": audit,
        "usage": {
            tag: cost.costs(value["records"])
            for tag, value in (
                ("order", src["order"]),
                ("read", plan["read"]),
                ("fix", part),
            )
        },
        "agreement": {
            r: dict(Counter(classify(group[r]) for group in rows.values()))
            for r in score.ORIGINS
        },
        "contrast": compare.contrast(rows, truth),
        "score": score.score(rows, truth, fixes),
        "checks": exceptions(rows, truth, fixes),
    }


def recover(root):
    part = f.finish(root)
    return {"source": f.DIGEST, "fix": part, "result": build(part)}


def verified():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST and obj["source"] == f.DIGEST)
    result = build(obj["fix"])
    need(h.encode(result) == h.encode(obj["result"]))
    return result


if __name__ == "__main__":
    x = verified()
    for key, d in x["score"]["all"]["sources"].items():
        print(
            key,
            {
                k: d[k]
                for k in (
                    "n",
                    "missing",
                    "hits",
                    "send",
                    "wrong_send",
                    "order",
                    "rule",
                    "readers",
                    "eligible",
                )
            },
        )
    print(h.encode(x["contrast"]["S_to_E"]))
    print(h.encode(x["score"]["other"]["new"]["selected"]))
    print(h.encode(x["score"]["advance"]))
    print(h.encode(x["usage"]))
