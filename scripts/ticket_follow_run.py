"""R405. Reconcile every follow-up and its operation sequence before grading."""

from scripts import ticket_follow as t

h, need = t.h, t.need
DOC = t.DOC.with_name("TICKET_FOLLOW_RUN.json")
DIGEST = None


def collect(root):
    return t.play(root)


def decode(plan, packet):
    replies, usage = t.traces.first.run.prior.unpack(plan, packet, t.DIGEST)
    need(usage["total"] == len(replies) * len(t.ARMS))
    need(all(set(row) == set(t.ARMS) for row in replies.values()))
    return replies, usage


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST)
    return decode(t.verified(), data)
