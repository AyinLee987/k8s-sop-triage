"""R399. Seal three-way actions separately from all grading."""

from scripts import override_audit as t

h, need = t.h, t.need
DOC = t.DOC.with_name("OVERRIDE_AUDIT_RUN.json")
DIGEST = "03bf5bb00c231cb1e42f221e17d231198a2a5addcb7faa0721cd8f068898c046"


def collect(root):
    return t.play(root)


def decode(packet):
    plan = t.verified()
    raw, cost = t.prior.unpack(plan, packet, expected_input=t.DIGEST, actions=t.ACTIONS)
    need(cost["total"] == 168 and raw.keys() == plan["features"].keys())
    need(all(group.keys() == {"B1", "B2", "C1", "C2"} for group in raw.values()))
    return {
        k: {
            slot: answer["action"] if answer else None for slot, answer in group.items()
        }
        for k, group in raw.items()
    }, cost


def verified():
    packet = h.get(DOC)
    need(h.digest(packet) == DIGEST)
    return decode(packet)
