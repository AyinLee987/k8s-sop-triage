"""Compare periodic observations across time windows without labelling probe identities."""

from __future__ import annotations

import itertools
from statistics import median

from triage.log_time import NS, timestamp_ns

MS = NS // 1_000
PERIOD = 10 * NS


def require(ok):
    if not ok:
        raise ValueError("unknown phase")


def wrap(delta):
    return (delta + PERIOD // 2) % PERIOD - PERIOD // 2


def _slice(times, window):
    a, b = window
    return [t for t in times if a <= t < b]


def _verify(times):
    require(all(type(t) is int for t in times))
    require(all(a < b for a, b in itertools.pairwise(times)))


def _pair(cart, front):
    return [median([a - b for a, b in zip(cart[i::2], front[i::2])]) for i in (0, 1)]


def ordered(cart, front, windows):
    """Ordinal baseline. Do not silently scale or wrap a drift of many whole periods."""
    rows = []
    for w in windows:
        cs, fs = _slice(cart, w), _slice(front, w)
        require(min(len(cs), len(fs)) >= 2)
        gaps = _pair(cs, fs)
        rows.append(
            {
                "cart": len(cs),
                "front": len(fs),
                "unpaired": abs(len(cs) - len(fs)),
                "offset_ms": [round(v / MS, 3) for v in gaps],
            }
        )
    return {
        "windows": rows,
        "shift_ms": [
            round(b - a, 3)
            for a, b in zip(rows[0]["offset_ms"], rows[1]["offset_ms"], strict=True)
        ],
    }


def lanes(times, windows):
    """Choose the quiet half-cycle once. Keep complete cycles even between the windows."""
    _verify(times)
    a, b = windows[0]
    c, d = windows[1]
    require(a < b < c < d)
    seed = _slice(times, (a, a + PERIOD))
    require(len(seed) == 2)
    x, y = seed
    require(y - x != PERIOD // 2)
    zero = (x + y) // 2 + (PERIOD // 2 if y - x < PERIOD // 2 else 0)
    # The cut must sit near the middle of the larger quiet interval.
    zero = a + ((zero - a) % PERIOD)
    frames = []
    for begin in range(zero, d - PERIOD + 1, PERIOD):
        frame = _slice(times, (begin, begin + PERIOD))
        require(len(frame) == 2)
        require(min(frame[0] - begin, begin + PERIOD - frame[1]) >= 100 * MS)
        frames.append((begin, frame))
    require(len(frames) >= 4)
    for (_, left), (_, right) in itertools.pairwise(frames):
        require(
            all(abs(v - u - PERIOD) <= NS for u, v in zip(left, right, strict=True))
        )
    outcome = []
    for start, end in windows:
        parts = {
            n: pair
            for n, (t, pair) in enumerate(frames)
            if start <= t and t + PERIOD <= end
        }
        require(len(parts) >= 3)
        for seq in zip(*parts.values(), strict=True):
            origin = seq[0]
            phase = [wrap(t - origin) for t in seq]
            center = median(phase)
            require(all(abs(t - center) <= 100 * MS for t in phase))
        outcome.append(parts)
    return outcome


def phase(cart, front, windows):
    c = lanes(cart, windows)
    f = lanes(front, windows)
    matches = []
    for order in ((0, 1), (1, 0)):
        shifts = []
        for i, j in enumerate(order):
            offsets = []
            for cs, fs in zip(c, f, strict=True):
                # Align calendar cycles using a single period grid, never nearest response.
                both = [(cs[k], fs[k]) for k in sorted(cs.keys() & fs.keys())]
                require(len(both) >= 3)
                anchor = both[0][0][i] - both[0][1][j]
                offsets.append(
                    wrap(anchor + median([wrap(x[i] - y[j] - anchor) for x, y in both]))
                )
            shifts.append(round(wrap(offsets[1] - offsets[0]) / MS, 3))
        matches.append(shifts)
    return {
        "cycles": [
            [len(a), len(b), len(a.keys() & b.keys())]
            for a, b in zip(c, f, strict=True)
        ],
        "shifts_ms": matches,
    }


def similar(pair):
    return len(pair) == 2 and all(500 <= v <= 700 for v in pair)


def logs(source, first):
    pages = {}
    nodes = set()
    uids = set()
    for app in ("cartservice", "frontend", "uptime-checker"):
        candidates = [
            x
            for x in source["resources"]["pods"]
            if x["metadata"]["labels"].get("app") == app
        ]
        require(len(candidates) == 1)
        pod = candidates[0]
        nodes.add(pod["spec"]["nodeName"])
        uids.add(pod["metadata"]["uid"])
        statuses = pod["status"]["containerStatuses"]
        require(
            len(statuses) == 1
            and statuses[0]["ready"]
            and statuses[0]["restartCount"] == 0
        )
        require(timestamp_ns(statuses[0]["state"]["running"]["startedAt"]) < first)
        ready = [x for x in pod["status"]["conditions"] if x["type"] == "Ready"]
        require(
            len(ready) == 1
            and ready[0]["status"] == "True"
            and timestamp_ns(ready[0]["lastTransitionTime"]) < first
        )
        boxes = pod["spec"]["containers"]
        require(len(boxes) == 1 and boxes[0]["name"] == statuses[0]["name"])
        if app != "uptime-checker":
            for key in ("livenessProbe", "readinessProbe"):
                spec = boxes[0][key]
                require(spec["periodSeconds"] == 10)
                kind, port = (
                    ("grpc", 7070) if app == "cartservice" else ("httpGet", 8080)
                )
                require(spec[kind]["port"] == port)
        pages[app] = source["logs"][pod["metadata"]["name"] + " " + boxes[0]["name"]]
    require(len(uids) == 3 and len(nodes) == 1)
    return pages


def compare(cart, reference, windows):
    front = reference["all"]
    external = reference["external"]
    _verify(cart)
    _verify(front)
    _verify(external)
    require(set(external) <= set(front))
    known = set(external)
    filtered = [t for t in front if t not in known]
    naive = ordered(cart, front, windows)
    begin, end = windows[0][0], windows[1][1]
    span = (begin, end)
    unresolved = len(_slice(reference["unresolved"], span))
    secure = set(_slice(external, span))
    by_time = set(_slice(reference["only_time"], span))
    output = {
        "all": naive,
        "unresolved": unresolved,
        "matched": len(secure),
        "time_extra": len(by_time - secure),
        "time_missing": len(secure - by_time),
        "removed_per_window": [len(_slice(external, w)) for w in windows],
        "ordered_clean": None,
        "fixed": None,
        "similar_all": similar(naive["shift_ms"]),
        "mixing_sufficient": None,
    }
    if unresolved:
        return output
    clean = ordered(cart, filtered, windows)
    output["ordered_clean"] = clean
    try:
        linked = phase(cart, filtered, windows)
    except ValueError:
        return output
    output["fixed"] = linked
    output["mixing_sufficient"] = bool(
        output["similar_all"]
        and not similar(clean["shift_ms"])
        and not any(similar(v) for v in linked["shifts_ms"])
    )
    return output


def run(source, first, last):
    from scripts.probe_reference import identify

    require(
        timestamp_ns(source["start"]) <= first < last <= timestamp_ns(source["cut"])
    )
    windows = ((first, first + 120 * NS), (last - 150 * NS, last))
    pages = logs(source, first)
    # The identity check sorts by time for matching. Verify emission order first.
    for name in ("frontend", "uptime-checker"):
        stamps = [
            timestamp_ns(line.partition(" ")[0]) for line in pages[name].splitlines()
        ]
        require(all(t is not None for t in stamps) and stamps == sorted(stamps))
    cart = []
    for line in pages["cartservice"].splitlines():
        t, _, body = line.partition(" ")
        if body == "Checking CartService Health":
            stamp = timestamp_ns(t)
            require(stamp is not None)
            cart.append(stamp)
    return {
        str(tol): compare(
            cart, identify(pages["frontend"], pages["uptime-checker"], tol), windows
        )
        for tol in (10, 50, 100)
    }
