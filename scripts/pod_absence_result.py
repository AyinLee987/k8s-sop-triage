"""R366. Pair frozen pre-call alerts with separately checked server results."""

from scripts import log_retry_receipts as receipts
from scripts import pod_absence as trial
from scripts import pod_absence_score as tally

h, need = trial.h, trial.need
DOC = trial.DOC.with_name("POD_ABSENCE.json")
DIGEST = "bd752945171969ca9bb481eb2f4af0c0d2f3bd5e0addd804a7a73ead9de7c3a0"


def outcomes(stream):
    actual = []
    for c, w, r in stream:
        if w["command"][0] != "logs":
            continue
        if r is not None:
            need(not w["error"] and "digest" in c and w["sha"] == r["sha"])
            actual.append("ok")
        else:
            actual.append(receipts.verified_error(c, w, "A"))
    return actual


def pair(root):
    cases = trial.verified()
    labels = {}
    for k, stream in trial.archives(root):
        need(h.digest(stream) == cases[k]["receipt"])
        need(
            trial.predict(stream)
            == {key: v for key, v in cases[k].items() if key != "receipt"}
        )
        labels[k] = outcomes(stream)
    need(labels.keys() == cases.keys())
    result = tally.score(cases, labels)
    need(not result["excluded"])
    return {"plan": trial.DIGEST, "outcomes": labels, "results": result}


def verified():
    cases = trial.verified()
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and data["plan"] == trial.DIGEST)
    need(data["results"] == tally.score(cases, data["outcomes"]))
    return data["results"]


if __name__ == "__main__":
    results = verified()
    print(results["totals"], results["after"])
    for w, groups in results["windows"].items():
        print(
            w,
            {
                k: [item[z] for z in ("first", "repeat", "ok", "other")]
                for k, item in groups.items()
            },
        )
    print(results["checks"], results["stop_at_A"])
