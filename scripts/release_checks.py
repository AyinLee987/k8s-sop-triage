"""R353. Adding review targets to an archive is a list comparison, not a new diagnosis."""

from collections import Counter

from scripts import liveness_result as early
from scripts import release_budget as ranking
from scripts import release_receipts as source

h, need = source.h, source.need
DOC = source.DOC.with_name("RELEASE_CHECKS.json")
DIGEST = "471ca78d2923ce285e9009b007f708ed530d8c3281cea52d4e44bfbca6562f21"


def merge(before, targets, gold):
    if before is None:
        return {"missing": True}
    names = set(before)
    after = names | set(targets)
    correct = set(gold)
    return {
        "before": sorted(names),
        "combined": sorted(after),
        "new_true": sorted((after - names) & correct),
        "new_extra": sorted(after - names - correct),
        "before_exact": names == correct,
        "after_exact": after == correct,
    }


def comparison(picks, truth, budget):
    detail = {}
    paired = []
    after = []
    gain = []
    loss = []
    missing = []
    extras = []
    for k, gold in truth.items():
        changes = detail[k] = []
        for i, vote in enumerate(picks[k], 1):
            item = merge(vote, budget["cases"][k]["services"], gold)
            changes.append(item)
            if item.get("missing"):
                missing.append([k, i])
                continue
            extras.extend([k, i, n] for n in item["new_extra"])
        if any(x.get("missing") for x in changes):
            continue
        old = all(i["before_exact"] for i in changes)
        new = all(i["after_exact"] for i in changes)
        if old:
            paired.append(k)
        if new:
            after.append(k)
        if old and not new:
            loss.append(k)
        if new and not old:
            gain.append(k)
    dual = [k for k, names in truth.items() if len(names) > 1]
    recovered = [
        k for k in dual if k in after and all(i["new_true"] for i in detail[k])
    ]
    return {
        "before": paired,
        "after": after,
        "gain": gain,
        "loss": loss,
        "new_extra": extras,
        "missing": missing,
        "rows": detail,
        "dual_gains": recovered,
        "pass": len(recovered) == len(dual) == 2
        and not extras
        and not missing
        and budget["better"],
    }


def summarize(records):
    reasons = Counter()
    count = Counter()
    controller = Counter()
    for data in records.values():
        reasons.update(data["state"])
        count.update(
            {
                "counter_requests": len(data["counters"]),
                "changed": len(data["clean_changes"]),
                "clean_drops": len(data["clean_drop"]),
                "intact_drops": len(data["intact_drop"]),
            }
        )
        for row in data["services"].values():
            if row["active"]:
                controller["active"] += 1
                controller["confirmed"] += int(row["reported"])
                controller["pod_match"] += int(
                    row["server"] is not None and row["server"] == row["pod"]
                )
        for kind, page in data["requests"].items():
            count[kind] += 1
            for field in ("raw", "clean", "intact", "cpu_fragments"):
                count[field] += page[field]
    return {"states": dict(reasons), "sources": dict(count), "links": dict(controller)}


def build():
    records = source.verified()
    initial = early.verified()
    plan = early.sessions.verified()
    notes = early.sessions.selections(initial["block"], plan)
    truth = early.sessions.labels(records)
    meta = source.prior.verified()
    need(records.keys() == notes.keys() == meta.keys())
    read = {k: [votes["C1"], votes["C2"]] for k, votes in notes.items()}
    simple = {}
    for k, note in meta.items():
        names = note["rules"]["slow"]
        simple[k] = [names if len(names) == 1 else []]
    result = {}
    for policy, budget in ranking.compare(
        {k: v["services"] for k, v in records.items()}, truth
    ).items():
        result[policy] = {
            "budget": budget,
            "rule": comparison(simple, truth, budget),
            "C": comparison(read, truth, budget),
        }
    return {
        "receipts": source.DIGEST,
        "original": early.DIGEST,
        "summary": summarize(records),
        "result": result,
        "advance": result["all"]["C"]["pass"],
    }


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST == h.digest(build()))
    return data


if __name__ == "__main__":
    data = verified()
    print(data["summary"])
    for key, item in data["result"].items():
        print(
            key,
            {
                k: item["budget"][k]
                for k in ("selected", "cpu", "other", "latest", "better")
            },
        )
        for method in ("rule", "C"):
            print(method, {k: v for k, v in item[method].items() if k != "rows"})
    print(data["advance"])
