"""R335. Separate veto harms from abstentions and from original Agent accuracy."""

from collections import Counter

from scripts import dispatch_archive as original
from scripts import method_predictions as predictions
from scripts import method_score
from scripts import path_result as prior

h, need = predictions.h, predictions.need
DOC = predictions.DOC.with_name("METHOD_RESULTS.json")
DIGEST = "cafe366f8ce9b92a5b70d79a2a88450abee34c3a2905cbef6c550edff8dc4213"
DEVELOPMENT = {("emailservice", "delay"), ("productcatalogservice", "cpu")}


def dominates(a, b):
    preferred = a["removed_wrong"], -a["lost_correct"]
    comparator = b["removed_wrong"], -b["lost_correct"]
    return preferred != comparator and all(
        x >= y for x, y in zip(preferred, comparator, strict=True)
    )


def qualifies(layer):
    candidates = layer["methods"]
    main = candidates["same"]
    return (
        main["removed_wrong"] > 0
        and main["lost_correct"] == 0
        and all(dominates(main, candidates[name]) for name in ("exists", "any"))
    )


def population(pred, labels, rows=None):
    targets = {k: r["service"] for k, r in labels.items()}
    return method_score.score(pred, targets, rows)


def count_labels(labels):
    counts = Counter((r["service"], r["fault"]) for r in labels.values())
    return [[service, fault, n] for (service, fault), n in sorted(counts.items())]


def build(new):
    data = predictions.verified()
    old = original.truth()
    records = original.verified()["rows"]
    primary = data["old"]["predictions"]
    transfer = data["new"]["predictions"]
    need(
        primary.keys() == old.keys() == records.keys() and transfer.keys() == new.keys()
    )

    def subset(dev):
        keys = [
            k
            for k, label in old.items()
            if ((label["service"], label["fault"]) in DEVELOPMENT) == dev
        ]
        return population(
            {k: primary[k] for k in keys},
            {k: old[k] for k in keys},
            {k: records[k] for k in keys},
        )

    results = {
        "old": population(primary, old, records),
        "development": subset(True),
        "outside": subset(False),
        "new": population(transfer, new),
    }
    need(results["development"]["n"] == 6 and results["outside"]["n"] == 84)
    ref = prior.verified()["modes"]["normalized"]["advice"]["all"]
    full = results["old"]["methods"]["keep"]
    need(
        full["kept_correct"] == ref["hit"]
        and full["kept_wrong"] + ref["hit"] == ref["issued"]
    )
    for key, field in (("gain", "could_fix"), ("loss", "could_spoil")):
        need(full["send"]["total"][key] == ref[field])
    gates = {k: qualifies(results[k]) for k in ("outside", "new")}
    impact = results["old"]["methods"]["same"]["send"]["total"]
    advance = any(gates.values())
    return {
        "source": predictions.DIGEST,
        "baseline": prior.DIGEST,
        "new_labels": new,
        "new_composition": count_labels(new),
        "results": results,
        "qualifies": gates,
        "advance": advance,
        "consider_change": advance and impact["gain"] > 0 and impact["loss"] == 0,
    }


def verified():
    obj = h.get(DOC)
    need(
        h.digest(obj) == DIGEST and h.encode(build(obj["new_labels"])) == h.encode(obj)
    )
    return obj


if __name__ == "__main__":
    doc = verified()
    for key, layer in doc["results"].items():
        print(key, layer["n"], layer["pool"], h.encode(layer["opportunities"]))
        for name, stats in layer["methods"].items():
            scores = stats["send"]
            counts = (
                []
                if not scores
                else [
                    scores["total"][i]
                    for i in (
                        "gain",
                        "loss",
                        "restored",
                        "forgone",
                        "unchanged",
                        "still_wrong",
                    )
                ]
            )
            print(name, stats["removed_wrong"], stats["lost_correct"], *counts)
    print(h.encode(doc["qualifies"]), doc["advance"], doc["consider_change"])
