"""R333. Freeze the visible cards and rebuild the blind review with each quoted span."""

from scripts import dispatch_archive as a
from scripts import dispatch_reader as reader

e, h, need = a.e, a.h, a.need
FOLDER = "dispatch333"
DOC = a.s.DOC / "DISPATCH_READS.json"
DIGEST = "710400dbe8f8e7ec603909d67910db15e1e4c00ec0ccfb2eb201d5a2bea418b6"


def plan(root):
    obj = a.verified()
    need(not obj["score"]["skip_models"])
    rows, cards = a.extract(root)
    need(h.encode(obj["rows"]) == h.encode(rows))
    services = e.verified()["services"]
    task = reader.build(cards, services)
    lengths = {k: {r: len(cards[k, r]["evidence"]) for r in a.ORIGINS} for k in rows}
    return {
        "source": a.DIGEST,
        "jobs": task.jobs,
        "seal": task.seal(),
        "lengths": lengths,
        "prompts": h.digest([reader.REQUEST, reader.RISK]),
    }, task


def verified():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST and obj["source"] == a.DIGEST)
    before = a.verified()
    need(not before["score"]["skip_models"])
    keys = {(k, r) for k in before["rows"] for r in a.ORIGINS}
    need(h.encode(obj["jobs"]) == h.encode(reader.jobs(keys)))
    lengths = {(k, r): n for k, m in obj["lengths"].items() for r, n in m.items()}
    need(
        keys == lengths.keys()
        and all(type(x) is int and x > 0 for x in lengths.values())
    )
    need(obj["prompts"] == h.digest([reader.REQUEST, reader.RISK]))
    seal = obj["seal"]
    need(
        seal["model"] == h.EDITOR
        and seal["effort"] == "high"
        and seal["shape"] == h.digest(reader.SHAPE)
    )
    return obj


def check(item, width, choice, services):
    need(item.keys() == {"score", "span", "other", "bad_quote", "bad_other"})
    v = item["score"]
    need(v is None or (type(v) is int and 0 <= v <= 100))
    need(type(item["bad_quote"]) is bool and type(item["bad_other"]) is bool)
    if item["span"] is not None:
        start, end = item["span"]
        need(type(start) is int and type(end) is int and 0 <= start < end <= width)
        need(not item["bad_quote"])
    other = item["other"]
    if other is not None:
        need(other in services and other != choice and not item["bad_other"])


def collect(obj, part, rows, services):
    need(
        part["seal"] == obj["seal"] and h.encode(part["jobs"]) == h.encode(obj["jobs"])
    )
    batches = {}
    for (repeat, arm, origin, *tickets), data in a.prior.review.marks(part):
        need(repeat in (1, 2) and arm in reader.ARMS and len(tickets) == reader.SIZE)
        values = data["items"] if data else [None] * reader.SIZE
        for k, item in zip(tickets, values, strict=True):
            slot = (k, origin, arm, repeat)
            need(slot not in batches)
            if data is not None:
                need(type(item) is dict)
                check(
                    item,
                    obj["lengths"][k][origin],
                    rows[k][origin]["service"],
                    services,
                )
            batches[slot] = item
    ballots = {
        (k, r): {arm: [batches[k, r, arm, i] for i in (1, 2)] for arm in reader.ARMS}
        for k in rows
        for r in rows[k]
    }
    need(len(batches) == 4 * len(ballots))
    return ballots


def read(root, *, run=False):
    lock, task = plan(root)
    need(h.encode(lock) == h.encode(verified()))
    folder = root / FOLDER / "read"
    part, _ = e.play(task, folder, run)
    return {"part": part, "seconds": a.prior.elapsed(folder, part)}
