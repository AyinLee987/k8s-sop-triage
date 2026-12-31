"""R416. Join only after both blind timeline variants have been sealed."""

from scripts import clock_history as model
from scripts import clock_history_score as scorer
from scripts import partial_silence_result as prior

h, need, source = model.h, model.need, model.source
DOC = model.DOC.with_name("CLOCK_HISTORY_RESULT.json")
DIGEST = "730794c8706ae51103890d4bee354f5fa3298572f4989ffcf957f96183442cc5"


def collect():
    packet = model.verified()
    history = prior.model.verified()
    for day, stats in history["meta"].items():
        need(
            {k: v["sha256"] for k, v in stats.items()} == packet["days"][day]["digests"]
        )
    events = {}
    for k, item in prior.verified()["labels"].items():
        view = history["pages"][k]
        day = view["day"]
        start = (
            int(
                source.datetime.fromisoformat(day)
                .replace(tzinfo=source.ZONE)
                .timestamp()
            )
            * 1000
        )
        events[k] = {**item, "day": day, "minute": (view["cut"] - start) / model.MINUTE}
    results = {str(n): scorer.score(model.days(packet, n), events) for n in (5, 10)}
    need(
        all(
            len(x["close"]["ids"]) == 4 and len(x["events"]) == 45
            for x in results.values()
        )
    )
    return {
        "sources": [model.DIGEST, prior.model.DIGEST, prior.DIGEST],
        "scores": results,
        "passed": all(s["passed"] for s in results.values()),
    }


def verified():
    d = h.get(DOC)
    need(h.digest(d) == DIGEST and d == collect())
    return d


if __name__ == "__main__":
    data = verified()
    print(data["passed"])
    for n, d in data["scores"].items():
        print(n, d["episodes"], d["minutes"], d["missing"], d["unmatched"], d["gate"])
        print(d["groups"], d["close"])
        for k in d["close"]["ids"]:
            e = d["events"][k]
            print(
                k,
                e["minute"],
                e["handoff"],
                e["started"],
                e["history"],
                e["early"],
                e["handoff_gap"],
            )
