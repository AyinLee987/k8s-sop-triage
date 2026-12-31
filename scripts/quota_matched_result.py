"""R435. Keep independent scene sets and original omission definitions separate."""

from collections import Counter

from scripts import quota_matched as t

h, need = t.h, t.need
DOC = t.DOC.with_name("QUOTA_MATCHED_RESULT.json")
DIGEST = "e618efafa14e1c68c0b219219962ea27e0c41201cce7381ccb9eff451e1b1c35"
MODES = ("Au", "Ar", "Bu", "Br")


def historical():
    return {
        k: [
            v["service"],
            "non_cpu"
            if not v["service"]
            else "credited"
            if v["issue"] == "correct"
            else "missed",
        ]
        for k, v in t.holmes.previous.verified()["truth"].items()
    }


def excerpt():
    src = t.snapshot.t
    labels = src.counters.r.s.labels(src.verified()["cases"])
    answers = src.reads.choices(src.reads.verified())
    out = {}
    for key, causes in labels.items():
        cpu = [k for k, m in causes.items() if m == "cpu"]
        if not cpu:
            out[key] = [None, "non_cpu"]
            continue
        [name] = cpu
        marks = [
            v[name][0] for pair in answers[key]["L"].values() for v in pair if name in v
        ]
        out[key] = [
            name,
            "missed"
            if not marks
            else "dispatched"
            if "dispatch" in marks
            else "mentioned",
        ]
    return out


def summarize(cases, labels):
    need(cases.keys() == labels.keys())
    groups = {}
    for mode in MODES:
        by_case = {}
        for key, (target, status) in labels.items():
            picked, reason = cases[key][mode]
            by_case[key] = (
                reason if not picked else "hit" if picked == target else "wrong"
            )
        groups[mode] = {
            "decisions": by_case,
            "counts": dict(Counter(by_case.values())),
            "hit_questions": sorted(
                {k.split("-")[0] for k, s in by_case.items() if s == "hit"}
            ),
            "wrong_no_cpu": [
                k for k, s in by_case.items() if s == "wrong" and not labels[k][0]
            ],
            "missed_hits": [
                k for k, s in by_case.items() if s == "hit" and labels[k][1] == "missed"
            ],
        }
    a, b = (groups[m] for m in ("Ar", "Br"))
    lost = [
        k
        for k, r in b["decisions"].items()
        if r == "hit" and a["decisions"][k] != "hit"
    ]
    wrong = [
        k
        for k, r in a["decisions"].items()
        if r == "wrong" and b["decisions"][k] != "wrong"
    ]
    extra = sorted(set(a["missed_hits"]) - set(b["missed_hits"]))
    removed = [
        [k, n] for k, x in cases.items() for n, p in x["pool"].items() if not p["drop"]
    ]
    return {
        "modes": groups,
        "labels": labels,
        "lost": lost,
        "new_wrong": wrong,
        "extra": extra,
        "gate": bool(extra and not lost and not wrong),
        "removed": removed,
        "removed_cpu": [x for x in removed if x[1] == labels[x[0]][0]],
        "later": [k for k, v in cases.items() if v["later_A"]],
        "unequal": [k for k, v in cases.items() if v.get("mixed_window")],
    }


def collect():
    data = t.verified()
    left = summarize(data["history"], historical())
    right = summarize(data["snapshot"], excerpt())
    shared = sorted({k.split("-")[0] for k in left["labels"]} & set(right["labels"]))
    return {
        "inputs": [t.DIGEST, t.holmes.previous.DIGEST, t.snapshot.t.reads.DIGEST],
        "history": left,
        "snapshot": right,
        "shared": shared,
        "advance": left["gate"] and right["gate"],
    }


def verified():
    doc = h.get(DOC)
    need(h.digest(doc) == DIGEST == h.digest(collect()))
    return doc


if __name__ == "__main__":
    data = verified()
    for side in ("history", "snapshot"):
        for mode, pick in data[side]["modes"].items():
            print(side, mode, pick["counts"], pick["missed_hits"])
