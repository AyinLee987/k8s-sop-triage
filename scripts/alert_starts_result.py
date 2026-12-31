"""R393. Compare RPC alone with requiring the two sources to agree at the same alert."""

from collections import Counter

from scripts import alert_starts as t
from scripts import alert_transfer_result as r
from scripts import first_alert_result as a

h, need = t.h, t.need
DOC = t.DOC.with_name("ALERT_STARTS_RESULT.json")
DIGEST = "228fe3ea3a1fd6ec8e25de18421f91f9f941942f74da5f3d7b2670bc8553ac83"


def evaluate(source, cases, truth, sent, arm):
    reasons = {}
    choices = {}
    direct = {}
    both = []
    after = []
    for k, row in cases.items():
        svc = row["trigger"]["rpc"]["pick"]
        direct[k] = svc
        label = truth[k]
        chosen = None
        if label["delta"] is None:
            reason = "no_alert"
        elif label["delta"] <= 0:
            reason = "early"
        elif not svc:
            reason = "no_rpc"
        else:
            w = source[k]["windows"][arm]
            if w["pick"] is None:
                reason = w["reason"]
            else:
                both.append(k)
                if svc == w["pick"]:
                    reason = "agree"
                    chosen = svc
                    if (
                        "marks" in source[k]
                        and any(0 <= v < 30 for v in source[k]["marks"][svc])
                        and arm == "wait"
                    ):
                        after.append(k)
                else:
                    reason = "conflict"
        choices[k] = chosen
        reasons[k] = reason
    rpc = a.compare(direct, truth, sent)
    joint = a.compare(choices, truth, sent)
    return {
        "reasons": dict(sorted(Counter(reasons.values()).items())),
        "available": sorted(both),
        "later_mark": sorted(after),
        "rpc": rpc,
        "joint": joint,
        "lost": sorted(set(rpc["hit"]) - set(joint["hit"])),
        "avoided": sorted(set(rpc["wrong"]) - set(joint["wrong"])),
    }


def collect():
    aligned = t.verified()
    q = t.t.verified()["cases"]
    u = t.a.verified()["cases"]
    qs = r.verified()["labels"]
    us = a.verified()["labels"]
    prior = r.d.verified()["rows"]
    sent = {
        k: {"case": k, "last": v["A1"]}
        for k, v in prior.items()
        if v["A1"]["dispatch"] == "send"
    }
    old = {k: v for k, v in a.reviews.verified()["pages"].items() if v["group"] in "TM"}
    rows = {}
    for name, subset in (
        ("all", q),
        ("without_q058", {k: v for k, v in q.items() if k != "q058"}),
    ):
        rows[name] = {m: evaluate(aligned, subset, qs, sent, m) for m in t.a.SHIFTS}
    rows["code"] = {m: evaluate(u, u, us, old, m) for m in t.a.SHIFTS}
    need(rows["all"]["now"]["rpc"]["hit"] == r.verified()["total"]["all"]["rpc"]["hit"])
    return {"inputs": [t.DIGEST, r.DIGEST, a.DIGEST], "results": rows}


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and data == collect())
    return data["results"]


if __name__ == "__main__":
    for group, rows in verified().items():
        for name, row in rows.items():
            print(group, name, row["reasons"], len(row["lost"]), len(row["avoided"]))
