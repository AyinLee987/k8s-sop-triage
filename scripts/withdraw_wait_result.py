"""R422. Compare the decision to issue a ticket across identical and widened intervals."""

from scripts import ticket_first_result as reference
from scripts import withdraw_wait_run as run
from scripts import withdraw_wait_score as scorer

t, h, need = run.t, run.h, run.need
DOC = t.DOC.with_name("WITHDRAW_WAIT_RESULT.json")
DIGEST = "005dd1c2aedc9b84b4a800089c70235e6db23936a76d8e23a31dfcee498f46e3"


def report(answers, usage, labels):
    truth = {k: labels[k] for k in answers}
    need(set(t.ARMS) == set(scorer.ARMS))
    result = scorer.score(answers, truth)
    need(result["groups"]["delay"]["n"] == 8 and result["groups"]["loss"]["n"] == 5)
    need(sum(row["n"] for row in result["all"]["arms"].values()) == usage["valid"])
    return {"sources": [run.DIGEST, reference.DIGEST], "score": result, "usage": usage}


def collect():
    return report(*run.verified(), reference.verified()["labels"])


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and data == collect())
    return data


if __name__ == "__main__":
    d = verified()
    s = d["score"]
    print(d["usage"], s["gate"], s["passed"])
    for k, r in s["groups"].items():
        print(
            k,
            {
                f: r[f]
                for f in ("complete", "stable", "reverse", "wobble", "with_error")
            },
        )
        print("arms", r["arms"])
        print("pairs", r["pairs"])
