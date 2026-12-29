"""Run private R177 sessions and separately reveal only already-seen observations."""

import secrets
from concurrent.futures import ThreadPoolExecutor

from scripts import checkout_recovery_notes as protocol
from scripts import rpc_handoffs as t

require, h = t.require, t.h


def material():
    require(h.EXECUTOR == "gpt-6.2-sol")
    rows = h.get(t.v.replay.FILE)
    t.sessions.release(rows)
    return rows


def enroll(path):
    rows = material()
    path.mkdir(parents=True, exist_ok=False)
    tokens = {slot: [secrets.token_hex(8) for _ in range(3)] for slot in t.design()}
    require(len({x for line in tokens.values() for x in line}) == 90)
    h.put(path / "tickets.json", tokens)
    h.put(path / "frozen.json", fingerprints(rows, tokens))


def fingerprints(rows, tokens):
    return {
        slot: h.digest(
            [
                t.request(rows[spec[0] - 1], spec, tokens[slot]),
                protocol.FORM,
                h.EXECUTOR,
                "high",
            ]
        )
        for slot, spec in t.design().items()
    }


def inputs(path):
    rows = material()
    tokens = h.get(path / "tickets.json")
    require(fingerprints(rows, tokens) == h.get(path / "frozen.json"))
    return rows, tokens


def perform(path, mode):
    require(mode in ("pilot", "rest", "audit", "audit_one"))
    if mode == "pilot":
        enroll(path)
    rows, tokens = inputs(path)
    audit = mode.startswith("audit")
    slots = list(t.design())
    if mode in ("pilot", "audit_one"):
        slots = slots[:1]
    if mode == "rest":
        requirements = perform(path, "audit_one")
        require(requirements["01"]["answer"] is not None)
        slots = slots[1:]

    def one(slot):
        spec = t.design()[slot]
        msg, replies = t.request(rows[spec[0] - 1], spec, tokens[slot])
        raw, proof = protocol.shift_session.one(
            path / slot, msg, replies, protocol.FORM, audit=audit
        )
        answer = protocol.unpack(raw)
        if not audit:
            print(slot, "verified" if answer else "incomplete", flush=True)
        return slot, {"answer": answer, "proof": proof}

    with ThreadPoolExecutor(max_workers=4) as workers:
        return dict(workers.map(one, slots))


def prefix(rows, results, slot, stage):
    """There is no answer key, final diagnosis or data from subsequent screens."""
    require(type(stage) is int and stage in (1, 2, 3))
    spec = t.design()[slot]
    answer = results[slot]["answer"]
    if not answer:
        return None
    return {
        "instructions": t.INTRO.split("请仅用 archive")[0] + t.ASK,
        "screens": t.pages(rows[spec[0] - 1], spec)[:stage],
        "registered": answer["notes"][:stage],
    }
