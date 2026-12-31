"""R396. Keep the audit decision sealed separately from any fresh replays."""

from scripts import cue_withdrawal as t
from scripts import startup_review_run as receipts

h, need = t.h, t.need
DOC = t.DOC.with_name("CUE_WITHDRAWAL_AUDIT.json")
DIGEST = "8feb249e288ceb3ab4bccec129268632056575a0ccf1680915e77b0396b1b968"


def collect(root):
    return t.play(root, "audit")


def unpack(packet, which):
    meta = t.verified()
    need(which in ("audit", "replay"))
    plan = {"names": meta["names"], **meta["tasks"][which]}
    return receipts.unpack(
        plan,
        packet,
        expected_input=t.DIGEST,
        actions=t.ACTIONS if which == "audit" else None,
    )


def decode(packet):
    raw, cost = unpack(packet, "audit")
    need(
        cost["total"] == 24
        and len(raw) == 12
        and all(set(arms) == {"C1", "C2"} for arms in raw.values())
    )
    return {
        k: {a: m["action"] if m else None for a, m in arms.items()}
        for k, arms in raw.items()
    }, cost


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST)
    return decode(data)
