"""R361. Bind selected services to the fixed answer set only after projecting visible receipts."""

from scripts import evidence_scope as e
from scripts import evidence_scope_score as score

h, need = e.h, e.need
DOC = e.DOC.with_name("EVIDENCE_SCOPE_CHECKS.json")
DIGEST = "c18e1507fe672b50c73c244c1ef297e53a488d368668a85197d2551f30100716"


def review():
    records = e.verified()
    truth = e.s.s.labels(e.p.verified())
    original = e.s.old.verified()["refs"]
    newer = e.prior.verified()["refs"]
    for row in records:
        k, run = row["case"], row["run"]
        old = (original if run[0] in "ABC" else newer)[k][run]
        if old is None:
            need(row["picks"] is None)
        else:
            need([[v["name"], v["ref"]] for v in row["picks"]] == [v[:2] for v in old])
    return {
        "source": e.DIGEST,
        "labels": h.digest(truth),
        "scores": score.evaluate(records, truth),
    }


def verified():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST == h.digest(review()))
    return obj


if __name__ == "__main__":
    grades = verified()["scores"]
    for group in ("primary", "example", "all"):
        data = grades[group]
        print(
            group,
            data["rows"],
            data["unique"]["all"],
            data["unique"]["V"],
            data["occurrences"]["V"],
        )
    print("advance", grades["advance"])
