"""R404. Quantify how many columns the roundoff test changes and what it costs."""

from scripts import scale_check as t
from scripts import scale_check_score as scorer
from scripts import source_disagreement_result as labels

h, need = t.h, t.need
DOC = t.DOC.with_name("SCALE_CHECK_RESULT.json")
DIGEST = "214bd7fcd10820353ec021ce2ec1c923753fb90aa79e43176095388e0be2b72a"


def describe(items, w):
    flags = [(k, flag) for k, row in items.items() for flag in row[w]["flags"]]

    def summary(field):
        affected = [k for k, v in flags if v[field]]
        return {"n": len(affected), "cases": sorted(set(affected))}

    return {
        "tested": len(flags),
        "cases": len({k for k, _ in flags}),
        "constant": summary("constant"),
        "adjacent": summary("one_step"),
        "bounded": summary("bounded"),
        "not_bounded": [
            [k, v["name"]] for k, v in flags if v["constant"] and not v["bounded"]
        ],
        "rank_differences": {
            arm: sorted(
                k
                for k, row in items.items()
                if [name for name, _ in row[w]["boards"]["base"]]
                != [name for name, _ in row[w]["boards"][arm]]
            )
            for arm in t.METHODS[1:]
        },
    }


def collect():
    items = t.verified()
    truth = labels.verified()["labels"]
    return {
        "sources": [t.DIGEST, labels.DIGEST],
        "observed": {w: describe(items, w) for w in scorer.WINDOWS},
        **scorer.score(items, truth),
    }


def verified():
    d = h.get(DOC)
    need(h.digest(d) == DIGEST and d == collect())
    return d


if __name__ == "__main__":
    d = verified()
    for w, arms in d["windows"].items():
        print(w, d["observed"][w]["constant"])
        for arm, v in arms.items():
            print(arm, v["top"], v["coverage"], v["email_rank"])
    print(d["gate"])
