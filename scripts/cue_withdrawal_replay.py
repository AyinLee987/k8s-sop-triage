"""R396. Release a complete factorial block only after validating its schedule."""

from scripts import cue_withdrawal_audit as audit

t, h, need = audit.t, audit.h, audit.need
DOC = t.DOC.with_name("CUE_WITHDRAWAL_REPLAY.json")
DIGEST = None


def collect(root):
    return {"audit": audit.DIGEST, "replay": t.play(root, "replay")}


def decode(packet):
    need(packet["audit"] == audit.DIGEST)
    answers, cost = audit.unpack(packet["replay"], "replay")
    need(cost["total"] == 160 and len(answers) == 12)
    for k, arms in answers.items():
        need(
            arms.keys()
            == {
                a + str(i + 1)
                for a in t.ARMS
                for i in range(6 if k in t.CONFLICT else 2)
            }
        )
    return answers, cost


def verified():
    audit.verified()
    data = h.get(DOC)
    need(h.digest(data) == DIGEST)
    return decode(data)
