"""R332. Publish no evidence text. Rebuild every input locally before using later answers."""

import re

from scripts import enum_reader as reader
from scripts import enum_sessions as e
from scripts import option_feedback as review

s, h, need = e.s, e.h, e.need
FIRST = s.DOC / "ENUM_FIRST.json"
DOC = s.DOC / "ENUM_READINGS.json"
FIRST_DIGEST = "9f202321665e6c7bf045e996a1b3f65939902c6c1668bc73240f51379b42ed69"
DIGEST = "e8f3e304c7e0f6e51e359b1fcc814e1590f07fd456f5da853ab7c21d885c3806"


def audit(part, lock, r):
    need(
        h.encode(part["jobs"]) == h.encode(lock["jobs"][r])
        and part["seal"] == lock["seals"][r]
    )
    rows = {}
    for key, record in review.marks(part):
        k, arm = key
        need((k, arm) not in rows)
        if record is not None:
            need(
                record.keys()
                == {"service", "dispatch", "sha", "order", "mention", "claim"}
            )
            need(re.fullmatch("[0-9a-f]{64}", record["sha"]))
            need(type(record["order"]) is bool and type(record["mention"]) is bool)
            need(record["dispatch"] in ("send", "hold"))
            if record["service"] is not None:
                need(record["service"] in lock["services"])
            else:
                need(arm.startswith("B"))
            if record["claim"] is not None:
                need(record["mention"] and record["claim"] in lock["services"])
                need(record["claim"] != record["service"])
        rows[k, arm] = record
    return rows


def elapsed(folder, part):
    values = {}
    for j in part["jobs"]:
        v = h.get(folder / j / "exit.json")["elapsed"]
        need(isinstance(v, (int, float)) and v >= 0)
        values[j] = v
    return values


def freeze(root, r):
    part, raw = e.wave(root, r)
    lock = e.verified()
    rows = audit(part, lock, r)
    need(set(raw) == {k for k, v in rows.items() if v is not None})
    times = elapsed(root / e.FOLDER / r, part)
    return {"input": e.DIGEST, "part": part, "seconds": times}, raw


def first():
    obj = h.get(FIRST)
    need(h.digest(obj) == FIRST_DIGEST and obj["input"] == e.DIGEST)
    audit(obj["part"], e.verified(), "1")
    return obj


def plan(root):
    old, raw = freeze(root, "1")
    need(old == first())
    new, extra = freeze(root, "2")
    raw.update(extra)
    answers = {(k, r): raw.get((k, r)) for k in s.inputs() for r in e.ORIGINS}
    services = e.verified()["services"]
    task = reader.build(answers, services)
    return (
        {
            "first": FIRST_DIGEST,
            "second": new,
            "reader": task.seal(),
            "jobs": task.jobs,
        },
        task,
        answers,
    )


def verified():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST and obj["first"] == FIRST_DIGEST)
    lock = e.verified()
    need(obj["second"]["input"] == e.DIGEST)
    rows = audit(first()["part"], lock, "1")
    rows.update(audit(obj["second"]["part"], lock, "2"))
    need(h.encode(obj["jobs"]) == h.encode(reader.jobs(rows)))
    seal = obj["reader"]
    need(
        seal["model"] == h.EDITOR
        and seal["effort"] == "high"
        and seal["shape"] == h.digest(reader.SHAPE)
    )
    return obj, {k: {r: rows[k, r] for r in e.ORIGINS} for k in sorted(s.inputs())}


def link(obj, part, rows, services):
    need(
        h.encode(part["jobs"]) == h.encode(obj["jobs"])
        and part["seal"] == obj["reader"]
    )
    observed = {}
    for (repeat, origin, *tickets), data in review.marks(part):
        need(repeat in (1, 2) and len(tickets) == reader.SIZE)
        values = data["votes"] if data is not None else [None] * reader.SIZE
        for k, choice in zip(tickets, values, strict=True):
            need(
                choice is None
                or (
                    rows[k][origin] is not None and (choice == "" or choice in services)
                )
            )
            slot = k, origin, repeat
            need(slot not in observed)
            observed[slot] = choice
    votes = {(k, r): [observed[k, r, i] for i in (1, 2)] for k in rows for r in rows[k]}
    need(len(votes) * 2 == len(observed))
    return review.p.join(rows, votes)


def read(root, *, run=False):
    packet, task, answers = plan(root)
    obj, rows = verified()
    need(h.encode(packet) == h.encode(obj))
    folder = root / e.FOLDER / "read"
    part, _ = e.play(task, folder, run)
    services = e.verified()["services"]
    votes = reader.votes(part, answers, services)
    result = link(obj, part, rows, services)
    need(review.p.join(rows, votes) == result)
    return {"part": part, "seconds": elapsed(folder, part)}, result
