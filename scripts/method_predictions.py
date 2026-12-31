"""R335. Fix all suggestions and alternatives without inspecting incident labels."""

from collections import Counter

from scripts import method_sample as s
from scripts import method_veto as v
from scripts import path_evidence as e

h, need = s.h, s.need
DOC = s.DOC.with_name("METHOD_PREDICTIONS.json")
DIGEST = "b80264cba5e4a385b3f59d87b84b6388ced0892c4c07fb27519600c7200cbff1"


def project(groups):
    scores = {}
    states = Counter()
    quality = Counter()
    for k, entry in groups.items():
        if entry is None:
            quality["missing"] += 1
            raw = {"pairs": [], "groups": []}
        else:
            raw = entry["normalized"]
        edges = e.panel(raw)["edges"]
        quality["complete"] += int(entry is not None)
        quality["pairs"] += sum(rec[4] for rec in raw["pairs"])
        quality["eligible"] += int(any(r[-1] in v.VALID for r in edges))
        quality["any_gap"] += int(any(r[-1] == "gap" for r in edges))
        states.update(r[-1] for r in edges)
        scores[k] = v.decide(raw)
    return {
        "quality": {
            k: quality[k]
            for k in ("complete", "missing", "pairs", "eligible", "any_gap")
        },
        "states": dict(sorted(states.items())),
        "predictions": scores,
    }


def build():
    old = e.p.verified()
    new = s.verified()
    known = e.build()["normalized"]
    prior = project(old)
    for k, entry in prior["predictions"].items():
        need(
            all(
                entry[attr] == known[k]["suggestion"][attr]
                for attr in ("service", "basis")
            )
        )
    extra = project({k: item["pairs"] for k, item in new.items()})
    return {
        "archive": e.p.DIGEST,
        "sample": s.DIGEST,
        "old": prior,
        "new": extra,
        "new_spans": sum(x["n"] for x in new.values()),
        "new_code_coverage": [
            [
                sum(x["status"][w][i] for x in new.values() if x["status"])
                for i in range(2)
            ]
            for w in (0, 1)
        ],
    }


def verified():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST and h.encode(obj) == h.encode(build()))
    return obj
