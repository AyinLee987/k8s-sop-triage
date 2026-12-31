"""R421. Validate run manifests and screen invalid model responses before any comparison."""

from scripts import handoff_first_run as prior
from scripts import outer_review as t

h, need = t.h, t.need
DOC = t.DOC.with_name("OUTER_REVIEW_RUN.json")
DIGEST = None


def collect(root):
    return t.play(root)


def decode(plan, packet, stage):
    need(stage in plan["stages"] and packet["stage"] == stage)
    replies, usage = prior.unpack(plan["stages"][stage], packet, t.DIGEST)
    need(replies.keys() == plan["panels"].keys() and len(replies) == 13)
    need(all(set(v) == set(t.ARMS) for v in replies.values()))
    need(usage["total"] == 39)
    return replies, usage


def verified():
    d = h.get(DOC)
    need(h.digest(d) == DIGEST)
    return decode(t.verified(), d, "one")
