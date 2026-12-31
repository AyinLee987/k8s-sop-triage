"""R412. Compare sealed observation coverage with the Telecom incident record."""

from collections import Counter, defaultdict
from datetime import datetime

from scripts import telecom_coverage as obs
from scripts import telecom_coverage_score as scorer

h, need = obs.h, obs.need
DOC = obs.DOC.with_name("TELECOM_COVERAGE_RESULT.json")
DIGEST = "b345cc28fb59f38b917ca7e72eb32fa9deb04932fa41d18f4ed3cd0db77eb179"


def labels(cuts, rows):
    need(next(rows) == ["level", "reason", "component", "timestamp", "datetime"])
    events = {}
    by_day = defaultdict(set)
    levels = defaultdict(Counter)
    ids = {stamp: k for k, stamp in cuts.items()}
    need(len(ids) == len(cuts))
    for level, reason, component, stamp, when in rows:
        stamp = int(stamp) * 1000
        levels[level][reason] += 1
        by_day[when[:10]].add(level)
        if when.startswith(obs.DAY):
            need(stamp in ids and ids[stamp] not in events)
            events[ids[stamp]] = {
                "level": level,
                "component": component,
                "reason": reason,
            }
    need(min(k for k, v in by_day.items() if {"pod", "service"} <= v) == obs.DAY)
    need(events.keys() == cuts.keys())
    return events, {k: dict(v) for k, v in levels.items()}


def report(data, events, taxonomy):
    s = scorer.score(data["windows"], events, taxonomy)
    need(s["taxonomy"]["n"] == 51 and s["n"] == 6)
    start = (
        int(datetime.fromisoformat(obs.DAY).replace(tzinfo=obs.ZONE).timestamp()) * 1000
    )
    short = [k for k, t in data["cuts"].items() if t - obs.WIDTH < start]
    return {
        "observations": obs.DIGEST,
        "labels": events,
        "taxonomy": taxonomy,
        "crosses_day_start": sorted(short),
        "score": s,
    }


def collect():
    data = obs.verified()
    return report(data, *labels(data["cuts"], obs.Source().rows("events")))


def verified():
    d = h.get(DOC)
    need(
        h.digest(d) == DIGEST
        and d == report(obs.verified(), d["labels"], d["taxonomy"])
    )
    return d


if __name__ == "__main__":
    d = verified()
    a = obs.verified()
    s = d["score"]
    print(a["trace"], d["crosses_day_start"], s["gate"], s["one_way_only"])
    print(s["by_level"])
    for k, v in s["tickets"].items():
        print(k, v["component"], v["metrics"], v["target_pairs"], v["qualified"])
    print(len(s["shared"]), s["shared"][:10])
