"""R416. Blind wall-clock evaluation with explicit gaps between alert episodes."""

from scripts import partial_silence as prior

h, need, source = prior.h, prior.need, prior.source
DOC = prior.DOC.with_name("CLOCK_HISTORY.json")
DIGEST = "35be66980bb8e7daae01f9f02a273c17be2bcbab9afd5a4c415766a00a22ca77"
MINUTE = 60000
START, END = 20, 360
HANDOFFS = tuple(range(45, END + 1, 15))


def observe(observations, start, n, span):
    """All records queried by support are strictly earlier than the observation."""
    need(span in (5, 10))
    counts = prior.support(observations, start + (n - span) * MINUTE, span * MINUTE)
    pick, meta = prior.decide(counts)
    return (meta["state"] if meta["testable"] else "gap", pick, counts.get(pick))


def encode(observations, start, span):
    runs = []
    stamps = []
    for n in range(START, END + 1):
        state, pick, counts = observe(observations, start, n, span)
        if pick:
            stamps.append([n, *counts])
        if runs and runs[-1][2:] == [state, pick]:
            runs[-1][1] = n
        else:
            runs.append([n, n, state, pick])
    return {"runs": runs, "evidence": stamps}


def unfold(data):
    out = {}
    for a, b, state, db in data["runs"]:
        need(
            a == START + len(out)
            and a <= b <= END
            and state in ("gap", "suggest", "whole", "tie", "other", "none")
        )
        need((state == "suggest") == bool(db))
        for i in range(a, b + 1):
            out[i] = (state, db)
    need(max(out, default=None) == END)
    need([n for n, _, _ in data["evidence"]] == [i for i, (_, db) in out.items() if db])
    need(all(0 < gap < total for _, total, gap in data["evidence"]))
    return out


def replay(minutes, checks):
    """Forget the cache when observability drops. A missing alert alone is not a gap."""
    previous = None
    current = None
    latest = None
    events = []
    gaps = []
    views = {}
    for n, (state, db) in sorted(minutes.items()):
        need(previous is None or n == previous + 1)
        previous = n
        if state == "gap":
            need(not db)
            latest = None
            gaps.append(n)
        if db:
            need(state == "suggest")
            if not current or current[2] != db:
                current = [n, n, db]
                events.append(current)
            current[1] = n
            latest = current
        else:
            current = None
        if n in checks:
            views[str(n)] = {
                "now": current.copy() if current else None,
                "history": latest.copy() if latest and n - latest[1] < 15 else None,
            }
    need(set(views) == set(map(str, checks)))
    return {"episodes": events, "missing": gaps, "handoffs": views}


def days(packet, span):
    return {
        day: replay(unfold(v[str(span)]), HANDOFFS) for day, v in packet["days"].items()
    }


def collect(progress=None):
    reader = prior.Reader()
    result = {}
    for day in prior.DAY:
        channels = {}
        digests = {}
        for table in ("container", "service"):
            records, info = reader.channels(day, table)
            need(channels.keys().isdisjoint(records))
            channels.update(records)
            digests[table] = info["sha256"]
        start = (
            int(
                source.datetime.fromisoformat(day)
                .replace(tzinfo=source.ZONE)
                .timestamp()
            )
            * 1000
        )
        result[day] = {
            "digests": digests,
            **{str(span): encode(channels, start, span) for span in [5, 10]},
        }
        if progress:
            progress(day, reader.remaining)
    return {"inventory": prior.INDEX, "days": result}


def verified():
    packet = h.get(DOC)
    need(h.digest(packet) == DIGEST and packet["inventory"] == prior.INDEX)
    need(sorted(packet["days"]) == prior.DAY)
    for v in packet["days"].values():
        for span in (5, 10):
            unfold(v[str(span)])
    return packet
