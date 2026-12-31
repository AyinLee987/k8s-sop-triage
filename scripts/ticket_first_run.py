"""R405. Verify raw decisions before any service annotation is consulted."""

from scripts import handoff_first_run as prior
from scripts import ticket_first as t

h, need = t.h, t.need
DOC = t.DOC.with_name("TICKET_FIRST_RUN.json")
DIGEST = "3c6520ab6c64416f9af054ea288baedbda4affe9372d2536b01d6228bbe73e89"


def collect(root):
    return t.play(root)


def decode(d, plan):
    answers, usage = prior.unpack(plan, d, t.DIGEST)
    need(
        len(answers) == usage["total"]
        and all(v.keys() == {"first"} for v in answers.values())
    )
    return {k: v["first"] for k, v in answers.items()}, usage


def verified():
    d = h.get(DOC)
    need(h.digest(d) == DIGEST)
    first, usage = decode(d, t.verified())
    need(len(first) == 78)
    return first, usage
