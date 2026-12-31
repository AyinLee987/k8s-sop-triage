"""R369. Resolve stance agreement from the sealed extractions, before joining any key."""

from collections import Counter

from scripts import progress_window as study

h, need = study.h, study.need
DOC = study.DOC.with_name("PROGRESS_READS.json")
DIGEST = "4d2b11b8c1a8bed325f6d4eea9f544e4fca586a2301d9602627f791b2524febe"
DIRECT = ("cpu", "app", "network")
FIRM = ("assert", "exclude")


def recover(root):
    rows = study.execute(root)
    elapsed = {j: h.get(root / study.FOLDER / j / "exit.json")["elapsed"] for j in rows}
    return {"input": study.DIGEST, "data": rows, "seconds": elapsed}


def verified():
    doc = h.get(DOC)
    need(h.digest(doc) == DIGEST and doc["input"] == study.DIGEST)
    need(
        doc["data"].keys() == doc["seconds"].keys() == study.verified()["order"].keys()
    )
    return doc


def decode_pair(a, b, length):
    """Unambiguous agreement on one mechanism/stance with a shared quote span."""
    if a is None or b is None:
        return {
            "missing": True,
            "agreed": [],
            "disputed": [],
            "stance": [],
            "labels_differ": None,
        }
    index = {}
    for r, marks in enumerate((a, b)):
        for name, kind, stance, start, stop in marks:
            need(
                name in study.SERVICES + ["unknown"]
                and kind in study.KINDS
                and stance in study.DECISIONS
            )
            need(0 <= start < stop <= length)
            if name == "unknown" or kind not in DIRECT or stance not in FIRM:
                continue
            index.setdefault((name, kind), [[], []])[r].append((stance, start, stop))
    confirmed, disputed = [], []
    for (name, kind), (left, right) in sorted(index.items()):
        overlap = [
            [max(i, k), min(j, l)]
            for _, i, j in left
            for _, k, l in right
            if max(i, k) < min(j, l)
        ]
        stances = {s for s, _, _ in left + right}
        if len(stances) == 1 and overlap:
            confirmed.append([name, kind, next(iter(stances)), *min(overlap)])
        else:
            disputed.append([name, kind])
    labels = [sorted({tuple(m[:3]) for m in pair}) for pair in (a, b)]
    return {
        "missing": False,
        "agreed": confirmed,
        "disputed": disputed,
        "stance": [sorted({m[2] for m in marks}) for marks in (a, b)],
        "labels_differ": labels[0] != labels[1],
    }


def paired(lock, reads):
    slots = {}
    times = reads["seconds"]
    cost = Counter(attempts=len(times), valid=0, recorded=0, input=0, output=0, cache=0)
    for j, (k, i, r) in lock["order"].items():
        row = reads["data"][j]
        need(r in (1, 2) and times[j] >= 0)
        need(bool(row["issue"]) == (row["marks"] is None))
        if row["usage"] is not None:
            inp, out, cached = row["usage"]
            need(inp >= cached >= 0 and out >= 0)
            cost.update(recorded=1, input=inp, output=out, cache=cached)
        if row["marks"] is not None:
            cost["valid"] += 1
        slot = slots.setdefault((k, i), {})
        need(r not in slot)
        slot[r] = j
    points = {}
    for k, case in lock["timeline"].items():
        for i, n in enumerate(case["notes"], 1):
            slot = slots.pop((k, i))
            a, b = [slot[r] for r in (1, 2)]
            point = decode_pair(
                reads["data"][a]["marks"], reads["data"][b]["marks"], n["length"]
            )
            point["readers"] = [a, b]
            point["max_seconds"] = max(times[a], times[b])
            point["sum_seconds"] = round(times[a] + times[b], 3)
            points[k, i] = point
    need(not slots)
    return points, dict(cost)
