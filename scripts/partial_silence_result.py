"""R415. Only join the incident labels after daily picks have been frozen."""

from scripts import partial_silence as model
from scripts import partial_silence_score as scorer

h, need, source = model.h, model.need, model.source
DOC = model.DOC.with_name("PARTIAL_SILENCE_RESULT.json")
DIGEST = "39520d803f59340781045f6448e484d000a618d971227daa7ce7490bc7c8f1d0"


def labels(pages, rows):
    seen = {}
    events = {v["cut"]: k for k, v in pages.items() if k.startswith("e")}
    need(
        len(events) == 45
        and next(rows) == ["level", "reason", "component", "timestamp", "datetime"]
    )
    for level, reason, component, stamp, when in rows:
        if when.startswith(source.DAY):
            continue
        k = events[int(stamp) * 1000]
        need(k not in seen and when.startswith(pages[k]["day"]))
        seen[k] = {"level": level, "reason": reason, "component": component}
    need(set(seen) == set(events.values()))
    return dict(sorted(seen.items()))


def report(pages, truth):
    s = scorer.score(pages, truth)
    need(s["gate"]["coverage"] and len(s["node"]) == 20)
    return {"source": model.DIGEST, "labels": truth, "score": s}


def collect():
    pages = model.verified()["pages"]
    return report(pages, labels(pages, source.Source().rows("events")))


def verified():
    d = h.get(DOC)
    need(h.digest(d) == DIGEST and d == report(model.verified()["pages"], d["labels"]))
    return d


if __name__ == "__main__":
    d = verified()
    s = d["score"]
    print(s["gate"], s["databases"], s["vs_mapped"])
    pages = model.verified()["pages"]
    for k in s["close"]:
        v = pages[k]
        target = d["labels"][k]["component"]
        print(
            k,
            target,
            v["day"],
            v["picks"],
            {name: mode["counts"].get(target) for name, mode in v["modes"].items()},
        )
    for m, v in s["methods"].items():
        print(
            m,
            v["hit"],
            v["wrong_db"],
            len(v["other"]),
            len(v["node"]),
            s["unlabelled"]["methods"].get(m),
        )
    print(s["modes"]["main"], s["unlabelled"]["modes"]["main"])
