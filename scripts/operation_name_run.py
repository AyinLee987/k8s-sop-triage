"""R407. Preserve errors and distinguish a missing answer from no matched control."""

from scripts import handoff_first_run as prior
from scripts import operation_name as t

h, need = t.h, t.need
DOC = t.DOC.with_name("OPERATION_NAME_RUN.json")
DIGEST = "bdacbf6c19ca7c2cd0e9d1a119f60339f5421fc7e52e4d6cbd4916222edaca15"


def collect(root):
    return t.play(root)


def decode(plan, data):
    answers, usage = prior.unpack(plan, data, t.DIGEST)
    need(answers.keys() == plan["groups"].keys())
    for k, meta in plan["groups"].items():
        controls = "C" in meta["ranks"]
        need(answers[k].keys() == (set("OXC") if controls else set("OX")))
    need(sum(len(v) for v in answers.values()) == usage["total"])
    return answers, usage


def verified():
    d = h.get(DOC)
    need(h.digest(d) == DIGEST)
    return decode(t.verified(), d)
