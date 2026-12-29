"""Run sealed three-screen sessions. R177 remains the default protocol."""

import secrets
from concurrent.futures import ThreadPoolExecutor

from scripts import checkout_recovery_notes as protocol
from scripts import rpc_handoffs as t

require, h = t.require, t.h


def material(trial=t):
    require(h.EXECUTOR == "gpt-6.2-sol")
    if hasattr(trial, "load_material"):
        return trial.load_material()
    rows = h.get(t.v.replay.FILE)
    t.sessions.release(rows)
    return rows


def enroll(path, trial=t):
    rows = material(trial)
    path.mkdir(parents=True, exist_ok=False)
    tokens = {slot: [secrets.token_hex(8) for _ in range(3)] for slot in trial.design()}
    require(len({x for line in tokens.values() for x in line}) == 3 * len(tokens))
    h.put(path / "tickets.json", tokens)
    h.put(path / "frozen.json", fingerprints(rows, tokens, trial))


def fingerprints(rows, tokens, trial=t):
    require(tokens.keys() == trial.design().keys())
    return {
        slot: h.digest(
            [
                trial.request(rows[spec[0] - 1], spec, tokens[slot]),
                protocol.FORM,
                h.EXECUTOR,
                "high",
            ]
        )
        for slot, spec in trial.design().items()
    }


def inputs(path, trial=t):
    rows = material(trial)
    tokens = h.get(path / "tickets.json")
    require(fingerprints(rows, tokens, trial) == h.get(path / "frozen.json"))
    return rows, tokens


def perform(path, mode, trial=t):
    require(mode in ("pilot", "rest", "audit", "audit_one"))
    if mode == "pilot":
        enroll(path, trial)
    rows, tokens = inputs(path, trial)
    audit = mode.startswith("audit")
    slots = list(trial.design())
    if mode in ("pilot", "audit_one"):
        slots = slots[:1]
    if mode == "rest":
        requirements = perform(path, "audit_one", trial)
        require(requirements["01"]["answer"] is not None)
        slots = slots[1:]

    def one(slot):
        spec = trial.design()[slot]
        msg, replies = trial.request(rows[spec[0] - 1], spec, tokens[slot])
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
