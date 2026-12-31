"""R330. Seal unlabelled output checks and both blind reading schedules."""

from scripts import option_claim as claim
from scripts import option_reader as reader
from scripts import option_sessions as a

s, h, need = a.s, a.h, a.need
DOC = s.DOC / "OPTION_CHECKS.json"
DIGEST = "edf9f806972a18676ed7c1ef07b84a602109d44b27dcaa59f0e02e7a6a562280"


def bound(root):
    need(
        sum(p.stat().st_size for p in (root / a.FOLDER).rglob("*") if p.is_file())
        < 256 * 1024**2
    )


def shape(services, origin):
    if origin == "first":
        return s.schema(services, True)
    return a.formats(services)["E" if origin == "E" else "S"]


def inspect(answer, services, origin):
    if answer is None:
        return None
    fmt = shape(services, origin)
    marked = a.mark(answer, fmt)
    allowed = fmt["properties"]["service"]["enum"]
    finding = claim.detect(answer["evidence"], marked["service"], services, allowed)
    start, end = finding["start"], finding["end"]
    name = finding["service"]
    if name is None:
        need(start is None and end is None)
    else:
        need(
            finding["mention"]
            and name in services
            and name in allowed
            and name != marked["service"]
        )
        need(
            0 <= start < end <= len(answer["evidence"])
            and answer["evidence"][start:end] == name
        )
    return {
        **marked,
        "mention": finding["mention"],
        "claim": name,
        "span": [start, end] if name else None,
    }


def rows_from(raw, pages):
    need(set(raw) == {(k, r) for k in pages for r in a.ORIGINS})
    return {
        k: {r: inspect(raw[k, r], p["services"], r) for r in a.ORIGINS}
        for k, p in pages.items()
    }


def scan(root):
    part, raw, prompts = a.sample(root)
    pages = s.inputs()
    rows = rows_from(raw, pages)
    task = reader.build(raw, next(iter(pages.values()))["services"])
    bound(root)
    return (
        {
            "base": a.DIGEST,
            "order": part,
            "rows": rows,
            "reader": task.seal(),
            "jobs": task.jobs,
        },
        task,
        raw,
        prompts,
    )


def verified():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST and obj["base"] == a.DIGEST)
    order = a.verified()
    need(
        obj["order"]["seal"] == order["seal"]
        and h.encode(obj["order"]["jobs"]) == h.encode(order["jobs"])
    )
    pages = s.inputs()
    rows = obj["rows"]
    need(
        rows.keys() == pages.keys()
        and all(tuple(x) == a.ORIGINS for x in rows.values())
    )
    need(obj["jobs"] == reader.jobs({(k, t): None for k in rows for t in rows[k]}))
    return obj


def read(root, *, run=False):
    src, task, raw, prompts = scan(root)
    need(src == verified())
    part, _ = s.play(task, root / a.FOLDER / "read", run)
    services = next(iter(s.inputs().values()))["services"]
    votes = reader.votes(part, raw, services)
    bound(root)
    return part, join(src["rows"], votes), raw, prompts


def join(rows, votes):
    need(votes.keys() == {(k, origin) for k, r in rows.items() for origin in r})
    result = {}
    for k, items in rows.items():
        result[k] = {}
        for origin, r in items.items():
            pair = votes[k, origin]
            need(len(pair) == 2)
            if r is None:
                need(pair == [None, None])
            result[k][origin] = {**r, "votes": pair} if r is not None else None
    return result
