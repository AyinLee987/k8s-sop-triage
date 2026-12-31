"""R417. Test fixed-time observations over all handoff offsets on one common incident set."""

from scripts import clock_history_result as previous
from scripts import handoff_phase as model

h, need = model.h, model.need
DOC = model.DOC.with_name("HANDOFF_PHASE_RESULT.json")
DIGEST = "e049df7518ed6eb4399b50ab4f44184d487ca958813bed06f1f7c0c44b76d74e"


def sources():
    schedules = model.verified()["schedule"]
    timelines = model.timeline.verified()
    prior = previous.verified()["scores"]
    labels = {
        k: {f: r[f] for f in ("minute", "day", "component", "reason", "level")}
        for k, r in prior["5"]["events"].items()
    }
    output = {}
    for n in model.SPANS:
        days = model.timeline.days(timelines, n)
        output[n] = []
        for i, record in enumerate(schedules[n]):
            sample = {d: model.expand(day, i, record[d]) for d, day in days.items()}
            if i == 0:
                for d, v in sample.items():
                    need(
                        v["handoffs"]
                        == {
                            t: p for t, p in days[d]["handoffs"].items() if int(t) < 360
                        }
                    )
            result = previous.scorer.score(sample, labels)
            need(sum(len(v["handoffs"]) for v in sample.values()) == 210)
            output[n].append(result)
    return output


def compare(before, after, ids):
    old, new = set(before) & ids, set(after) & ids
    return {
        "now": sorted(old),
        "history": sorted(new),
        "gain": sorted(new - old),
        "loss": sorted(old - new),
        "net": len(new) - len(old),
    }


def assess(records, common):
    targets = set(records[0]["close"]["ids"])
    others = targets - {"e11", "e16"}
    modes = {
        "all": targets,
        "common": targets & common,
        "ex11": targets - {"e11"},
        "ex16": targets - {"e16"},
        "ex_both": others,
        "other_common": others & common,
    }
    rows = []
    for i, s in enumerate(records):
        old = s["close"]["now"]
        new = s["close"]["history"]
        tests = {k: compare(old, new, ids) for k, ids in modes.items()}
        shared = all(
            tests[k]["net"] > 0 and not tests[k]["loss"] for k in ("all", "common")
        )
        rows.append(
            {
                "offset": i,
                "checks": tests,
                "shared": shared,
                "guard": s["gate"],
                "close": s["close"],
                "groups": s["groups"],
                "events": {k: s["events"][k] for k in sorted(targets)},
            }
        )
    gains = [r["offset"] for r in rows if r["shared"]]
    evidence = [r["offset"] for r in rows if r["checks"]["other_common"]["net"] > 0]
    checks = {
        "eight": len(gains) >= 8,
        "other": bool(evidence),
        **{
            k: all(v["guard"][k] for v in rows)
            for k in ("no_loss", "no_wrong_db", "no_other", "budget")
        },
    }
    by_event = {
        k: {
            tag: [v["offset"] for v in rows if k in v["close"][tag]]
            for tag in ("now", "history", "gain", "loss", "added_wrong_db")
        }
        for k in sorted(targets)
    }
    counts = {k: sum(r["checks"][k]["net"] > 0 for r in rows) for k in modes}
    return {
        "rows": rows,
        "counts": counts,
        "by_event": by_event,
        "gains": gains,
        "outside": evidence,
        "gate": checks,
        "passed": all(checks.values()),
    }


def report(data):
    valid = [
        {
            k
            for k, r in s["events"].items()
            if r["handoff"] is not None and r["handoff_gap"] is False
        }
        for summaries in data.values()
        for s in summaries
    ]
    common = set.intersection(*valid)
    scores = {n: assess(r, common) for n, r in data.items()}
    cross = []
    for s, t in zip(data["5"], data["10"], strict=True):
        cross.append(
            compare(s["close"]["now"], t["close"]["history"], set(s["close"]["ids"]))
        )
    return {"common": sorted(common), "scores": scores, "current5_to_history10": cross}


def collect():
    return {"sources": [model.DIGEST, previous.DIGEST], **report(sources())}


def verified():
    packet = h.get(DOC)
    need(h.digest(packet) == DIGEST and packet == collect())
    return packet


if __name__ == "__main__":
    d = verified()
    print(len(d["common"]), [c["net"] for c in d["current5_to_history10"]])
    for n, s in d["scores"].items():
        print(n, s["gate"], s["counts"], s["gains"], s["outside"])
        print(s["by_event"])
        print([len(r["groups"]["unlabelled"]["added"]) for r in s["rows"]])
        print([r["groups"]["other"]["added"] for r in s["rows"]])
