"""R336. Score previously frozen service choices and failure-propagation ablations."""

from collections import Counter

from scripts import method_result as source
from scripts import status_choices as c

h, need = c.h, c.need
DOC = c.DOC.with_name("STATUS_RESULTS.json")
DIGEST = "f7e5741d7facb18195a4b52333da1f2edf727765327b84eefda77ebcb8346666"


def report(choices, labels):
    truth = {k: row["service"] for k, row in labels.items()}
    need(choices.keys() == truth.keys())
    tally = {}
    for arm in ("A", "B", *c.ranking.COUNTS):
        decision = {k: x[arm] for k, x in choices.items()}
        counts = Counter(v for v in decision.values() if v is not None)
        tally[arm] = {
            "answers": sum(counts.values()),
            "hits": sum(truth[k] == v for k, v in decision.items()),
            "services": dict(sorted(counts.items())),
        }
    comparisons = {
        mode: c.ranking.compare(
            *[{k: x[mode][name] for k, x in choices.items()} for name in ("E", "F")],
            truth,
        )
        for mode in c.ranking.SCOPES
    }
    advance = all(x["passed"] for x in comparisons.values())
    return {"other": tally, "counts": comparisons, "advance": advance}


def build():
    choices = c.verified()["choices"]
    labels = source.verified()["new_labels"]
    return {
        "archive": c.DIGEST,
        "reference": source.DIGEST,
        "results": report(choices, labels),
    }


def verified():
    doc = h.get(DOC)
    need(h.digest(doc) == DIGEST and h.encode(doc) == h.encode(build()))
    return doc["results"]


if __name__ == "__main__":
    output = verified()
    print(h.encode(c.verified()["audit"]))
    print(h.encode(output))
