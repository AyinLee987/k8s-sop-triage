"""R422. Seal all four responses before linking original ticket labels."""

from scripts import handoff_first_run as executor
from scripts import withdraw_wait as t

h, need = t.h, t.need
DOC = t.DOC.with_name("WITHDRAW_WAIT_RUN.json")
DIGEST = "a5dd2987cc34d6ac81f443936d274d6536da48179d4a60fbb9eb0a72fd9f2f79"


def collect(root):
    return t.play(root)


def decode(plan, packet):
    answers, usage = executor.unpack(plan, packet, t.DIGEST)
    need(usage["total"] == 52 and len(answers) == 13)
    need(all(set(row) == set(t.ARMS) for row in answers.values()))
    return answers, usage


def verified():
    d = h.get(DOC)
    need(h.digest(d) == DIGEST)
    return decode(t.verified(), d)
