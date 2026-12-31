"""R417. Re-sample the unlabelled clock record at each of 15 equally spaced offsets."""

from scripts import clock_history as timeline

h, need = timeline.h, timeline.need
DOC = timeline.DOC.with_name("HANDOFF_PHASE.json")
DIGEST = "91c3f147e5d8f2cc2b1b8b975cea8bbb7067f128df552082b41b63d4726455db"
SPANS = ("5", "10")
OFFSETS = range(15)


def ticks(offset):
    need(type(offset) is int and offset in OFFSETS)
    return tuple(t + offset for t in range(45, 346, 15))


def project(observed, offset):
    """Compress empty handoffs without losing the full unobserved minute list."""
    day = timeline.replay(observed, ticks(offset))
    return {
        t: [v["now"], v["history"]] for t, v in day["handoffs"].items() if v["history"]
    }


def expand(day, offset, encoded):
    points = ticks(offset)
    need(set(encoded) <= set(map(str, points)))
    result = {}
    for t in points:
        now, hist = encoded.get(str(t), [None, None])
        need(not now or now == hist)
        result[str(t)] = {"now": now, "history": hist}
    return {"episodes": day["episodes"], "missing": day["missing"], "handoffs": result}


def collect():
    data = timeline.verified()["days"]
    schedules = {}
    for n in SPANS:
        times = {d: timeline.unfold(v[n]) for d, v in data.items()}
        schedules[n] = [{d: project(m, x) for d, m in times.items()} for x in OFFSETS]
    return {"source": timeline.DIGEST, "schedule": schedules}


def verified():
    d = h.get(DOC)
    need(h.digest(d) == DIGEST and d == collect())
    return d
