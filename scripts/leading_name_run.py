"""R409. Check the sealed pass before scoring either position."""

from scripts import handoff_first_run as prior
from scripts import leading_name as t

h, need = t.h, t.need
DOC = t.DOC.with_name("LEADING_NAME_RUN.json")
DIGEST = "fecb9ee1dbf1817ae7bdbd2491398ff229d450d67d85c0287006a8b77d7fc593"


def collect(root):
    return t.play(root)


def decode(plan, packet, stage):
    need(stage in plan["stages"] and packet["stage"] == stage)
    replies, usage = prior.unpack(plan["stages"][stage], packet, t.DIGEST)
    need(replies.keys() == plan["groups"].keys())
    need(all(set(v) == set(t.ARMS) for v in replies.values()))
    return replies, usage


def verified():
    d = h.get(DOC)
    need(h.digest(d) == DIGEST)
    return decode(t.verified(), d, "one")
