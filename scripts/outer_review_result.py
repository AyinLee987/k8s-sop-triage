"""R421. Compare a fresh service selection against the two original public choices."""

from scripts import outer_review_run as run
from scripts import outer_review_score as scorer
from scripts import query_joint_result as joint
from scripts import ticket_follow_run as follow

h, need, t = run.h, run.need, run.t
first = t.old.traces.first
DOC = t.DOC.with_name("OUTER_REVIEW_RESULT.json")
DIGEST = "78dd8c66b8a24f0d01e7e65633cb14d82fb6a73ddd60d056eb18dbf11f6cf327"


def history(ids):
    previous = first.run.verified()[0]
    changed = follow.verified()[0]
    truth = first.verified()["labels"]
    logs = t.old.traces.verified()
    pick = joint.verified()
    selected = pick["eligible"]["outer"]
    need(pick["advance"]["outer"] and set(pick["cases"]) == set(ids))
    return (
        {k: previous[k] for k in ids},
        {k: changed[k]["A"] for k in ids},
        {k: truth[k] for k in ids},
        {k: logs[k]["trace"][0][0] for k in ids},
        selected,
    )


def report(one, usage, second=None):
    inputs = history(sorted(one))
    answer = scorer.score(*inputs, one, second)
    need(sum(answer["all"]["one"][a]["valid"] for a in t.ARMS) == usage["valid"])
    return {
        "sources": [
            joint.DIGEST,
            first.run.DIGEST,
            follow.DIGEST,
            first.DIGEST,
            run.DIGEST,
        ],
        "score": answer,
        "usage": usage,
    }


def collect():
    return report(*run.verified())


def verified():
    d = h.get(DOC)
    need(h.digest(d) == DIGEST and d == collect())
    return d


if __name__ == "__main__":
    d = verified()
    s = d["score"]
    print(d["usage"], s["gate"], s["advance"])
    for k in ("all", "eligible", "rest"):
        v = s[k]
        print(k, v["errors"])
        for a, rows in {**v["baseline"], **v["one"]}.items():
            if a == "C_vs_B":
                print(a, rows)
            else:
                print(
                    a,
                    *[
                        len(rows[m])
                        for m in (
                            "service",
                            "first",
                            "exact",
                            "exact_wrong",
                            "false_error",
                        )
                    ],
                    rows["wrong_send"],
                )
