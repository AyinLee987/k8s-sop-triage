"""R450. Is a rate-limited secondary check even launchable before the slow read returns?"""

from scripts import cart_probe_starts as phase

h, need, old = phase.h, phase.need, phase.old
DOC = phase.DOC.with_name("CART_PROBE_TRIGGER.json")
DIGEST = "b6ce31803dd8465e8ab655bfa71ed268328cfb1940cb76b5ec5534bbb921a0dc"
MS = phase.MS
GAP = phase.PERIOD
SETTINGS = {
    "early": (0, 5, True),
    "main": (10, 5, True),
    "late": (25, 5, True),
    "all": (10, 5, False),
    "no_lag": (10, 0, True),
    "double_lag": (10, 10, True),
}
FIELDS = ("hit", "short", "tight", "unknown")


def calls():
    entries = old.verified()["rows"]
    paths = old.edges.verified()
    obs = h.get(phase.archive.DOC)["observations"]
    windows = {str(i): [] for i in range(1, 9)}
    for row, p, (post, outer, _, _) in zip(entries, paths, obs, strict=True):
        seq = row["seq"]
        w = windows[str(row["window"])]
        need(seq == len(w) + 1 and p["seq"] == seq and p["window"] == row["window"])
        start = (seq - 1) * phase.archive.r.trial.PERIOD + p["late_ns"] + post
        end = start + outer
        need(not w or w[-1]["end"] <= start)
        eligible = old.judge(row, 25)
        if eligible is None:
            begin, last, duration = start, end - 1, None
        else:
            a, b = row["read"]
            need(eligible["eligible"] and 0 <= a < b <= row["parent_ns"] <= outer)
            begin = start + a
            last = begin + outer - row["parent_ns"]
            duration = b - a
        w.append(
            {
                "seq": seq,
                "start": start,
                "end": end,
                "earliest": begin,
                "latest": last,
                "duration": duration,
            }
        )
    return windows


def trigger(row, delay):
    d = row["duration"]
    if d is None:
        # May be absent, too short or long enough to consume the slot.
        if row["earliest"] + delay >= row["end"]:
            return None
        return row["earliest"] + delay, row["end"] - 1, "unknown"
    if d <= delay:
        return None
    field = "short" if d < 25 * MS else "tight" if d - delay < 5 * MS else "hit"
    return row["earliest"] + delay, row["latest"] + delay, field


def advance(states, low, high, field, gap, cap):
    """Keep inclusive ranges of the last dispatch time for each feasible prefix.

    An expired cooldown schedules immediately. A blocked request is dropped.
    There is no discretion to save capacity for a later, slower call.
    """
    out = set()
    for earliest, latest, tally in states:
        if field == "unknown" or sum(tally) >= cap:
            out.add((earliest, latest, tally))
        if sum(tally) >= cap:
            continue
        # For a skip, some eligible time must be strictly before release.
        first_skip = max(earliest, low - gap + 1)
        if first_skip <= latest:
            out.add((first_skip, latest, tally))
        # For a send, some previous dispatch must leave enough time.
        first_send = max(low, earliest + gap)
        if first_send <= high:
            updated = tuple(
                n + int(f == field) for f, n in zip(FIELDS, tally, strict=True)
            )
            out.add((first_send, high, updated))
    need(out)
    return out


def replay(rows, wait, lag, limited):
    gap, cap = (GAP, 5) if limited else (0, len(rows))
    states = {(-gap, -gap, (0, 0, 0, 0))}
    nominal = []
    events = []
    for row in rows:
        candidate = trigger(row, (wait + lag) * MS)
        if candidate is None:
            continue
        lo, hi, field = candidate
        need(row["start"] <= lo <= hi < row["end"])
        states = advance(states, lo, hi, field, gap, cap)
        events.append([row["seq"], lo, hi, field])
        if field != "unknown":
            nominal.append(row["seq"])
    vectors = sorted({(*v, sum(v)) for _, _, v in states})
    candidates = (*FIELDS, "sent")
    limits = {
        f: [min(vals), max(vals)]
        for f, vals in zip(candidates, zip(*vectors, strict=True), strict=True)
    }
    return {
        "counts": limits,
        "possible": list(map(list, vectors)),
        "timers": events,
        "known_live": len(nominal),
    }


def collect():
    compare = phase.verified()["metrics"]["main"]
    rows = calls()
    need(sum(len(w) for w in rows.values()) == 192)
    out = {}
    for name, parms in SETTINGS.items():
        windows = {k: replay(w, *parms) for k, w in rows.items()}
        bounds = {
            m: [sum(w["counts"][m][i] for w in windows.values()) for i in (0, 1)]
            for m in (*FIELDS, "sent")
        }
        wins = [
            k
            for k, w in windows.items()
            if w["counts"]["hit"][0] > compare["windows"][k]["best"]
        ]
        out[name] = {
            "windows": windows,
            "bounds": bounds,
            "wins": wins,
            "known_live": sum(w["known_live"] for w in windows.values()),
        }
    main = out["main"]
    keep = (
        main["bounds"]["hit"][0] >= 15
        and len(main["wins"]) >= 2
        and all(w["counts"]["sent"][1] <= 5 for w in main["windows"].values())
    )
    return {"source": phase.DIGEST, "results": out, "advance": keep}


def verified():
    doc = h.get(DOC)
    need(h.digest(doc) == DIGEST and doc == collect())
    return doc


if __name__ == "__main__":
    for key, d in verified()["results"].items():
        print(key, d["bounds"], d["wins"])
