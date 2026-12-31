"""R408. Lock and validate direct and service-only responses without labels."""

from scripts import change_review as t
from scripts import ticket_audit_run as prior

h, need = t.h, t.need
DOC = t.DOC.with_name("CHANGE_REVIEW_RUN.json")
DIGEST = "a23e2c9703abcb4c2397b1f56f6b5cadf2bbbd1c1de240e51155110f2de6d118"


def collect(root):
    return t.play(root)


def decode(plan, packet):
    return prior.unpack(plan, packet, t.DIGEST, t.ARMS)


def verified():
    packet = h.get(DOC)
    need(h.digest(packet) == DIGEST)
    return decode(t.verified(), packet)
