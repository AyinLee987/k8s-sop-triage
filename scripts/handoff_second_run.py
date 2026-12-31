"""R403. Validate all three decisions for each valid first registration."""

from scripts import handoff_second as t

h, need = t.h, t.need
DOC = t.DOC.with_name("HANDOFF_SECOND_RUN.json")
DIGEST = None


def collect(root):
    return t.play(root)


def decode(plan, packet):
    answers, usage = t.first.unpack(plan, packet, t.DIGEST)
    need(len(answers) * len(t.ARMS) == usage["total"])
    need(all(set(v) == set(t.ARMS) for v in answers.values()))
    return answers, usage


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST)
    return decode(t.verified(), data)
