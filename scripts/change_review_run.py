"""R408. Lock and validate direct and service-only responses without labels."""

from scripts import change_review as t
from scripts import ticket_audit_run as prior

h, need = t.h, t.need
DOC = t.DOC.with_name("CHANGE_REVIEW_RUN.json")
DIGEST = None


def collect(root):
    return t.play(root)


def decode(plan, packet):
    return prior.unpack(plan, packet, t.DIGEST, t.ARMS)


def verified():
    packet = h.get(DOC)
    need(h.digest(packet) == DIGEST)
    return decode(t.verified(), packet)
