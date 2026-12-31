"""R409. Validate the repeat as a distinct batch with the precommitted order."""

from scripts import leading_name_result as prior

h, need, t = prior.h, prior.need, prior.t
DOC = t.DOC.with_name("LEADING_REPEAT_RUN.json")
DIGEST = "112f4246e4ddef8de557aaec670306abc63087d957f7ce36c56247d94c58d337"


def collect(root):
    need(prior.verified()["score"]["advance"])
    return t.play(root, False, "two")


def verified():
    need(prior.verified()["score"]["advance"])
    packet = h.get(DOC)
    need(h.digest(packet) == DIGEST)
    return prior.run.decode(t.verified(), packet, "two")
