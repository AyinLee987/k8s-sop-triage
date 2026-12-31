"""R430. Separate errors, visible disagreements and decisions unmade on the injected targets."""

from collections import Counter

from scripts import dispatch_line_run as run
from scripts import dispatch_line_score as score

plan, h, need = run.plan, run.h, run.need
DOC = run.DOC.with_name("DISPATCH_LINE_RESULT.json")
DIGEST = "4a97f797dde7e07fe3cf78c594e7bb028da0d16ef4fc05618c7e69bf0b3688a4"


def compare(read, truth):
    if read is None:
        return "invalid"
    sent = {s: v[1] for s, v in read.items() if v[0] == "dispatch"}
    if any(truth.get(s) != mechanism for s, mechanism in sent.items()):
        return "wrong"
    if sent == truth:
        return "complete"
    return "partial" if sent else "none"


def coverage(choices, truth):
    report = {}
    for model in score.MODELS:
        section = {}
        for phase in score.PHASES:
            scenes = {}
            counts = Counter()
            targets = Counter()
            for key, events in sorted(choices.items()):
                labels = truth[key]
                reads = events[phase][model]
                results = [compare(v, labels) for v in reads]
                scenes[key] = results
                counts.update(results)
                for read in reads:
                    if read is None:
                        continue
                    for service, mechanism in labels.items():
                        if service not in read:
                            targets["unlisted"] += 1
                        elif read[service][0] == "dispatch":
                            targets[
                                "right" if read[service][1] == mechanism else "wrong"
                            ] += 1
                        else:
                            targets[read[service][0]] += 1
            section[phase] = {
                "scenes": scenes,
                "reads": dict(counts),
                "targets": dict(targets),
                "twice_complete": [
                    k for k, states in scenes.items() if states == ["complete"] * 2
                ],
                "twice_wrong": [
                    k for k, states in scenes.items() if states == ["wrong"] * 2
                ],
            }
        start = set(section["E"]["twice_complete"])
        end = set(section["L"]["twice_complete"])
        report[model] = {
            **section,
            "lost": sorted(start - end),
            "gained": sorted(end - start),
        }
    return report


def cost(entries):
    usage = [r["usage"] for r in entries if r["usage"] is not None]
    return {
        "reads": len(entries),
        "measured": len(usage),
        "issues": dict(Counter(r["issue"] for r in entries if r["issue"])),
        "seconds": round(sum(r["seconds"] for r in entries), 3),
        "input": sum(x[0] for x in usage),
        "output": sum(x[1] for x in usage),
        "cached": sum(x[2] for x in usage),
    }


def collect():
    records = run.verified()
    cases = run.choices(records)
    truth = plan.r.s.labels(plan.r.p.verified())
    need(len(cases) == len(truth) == 11 and cases.keys() == truth.keys())
    summary = score.evaluate(cases, truth)
    jobs = plan.verified()["jobs"]
    budget = {
        model: cost(
            [records["entries"][j] for j, row in jobs.items() if row[2] == model]
        )
        for model in score.MODELS
    }
    return {
        "run": run.DIGEST,
        "score": summary,
        "coverage": coverage(cases, truth),
        "cost": budget,
    }


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST == h.digest(collect()))
    return data


if __name__ == "__main__":
    result = verified()
    print(h.encode({k: v for k, v in result["score"].items() if k != "rows"}))
    print(h.encode(result["cost"]))
