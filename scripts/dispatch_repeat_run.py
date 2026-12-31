"""R411. Read the complete repeat only under its own frozen assignment."""

from scripts import dispatch_reread_result as first

h, need, run = first.h, first.need, first.run
t = run.t
DOC = t.DOC.with_name("DISPATCH_REPEAT_RUN.json")
DIGEST = None


def collect(root):
    need(first.verified()["advance"])
    return t.play(root, False, "two")


def verified():
    need(first.verified()["advance"])
    packet = h.get(DOC)
    need(h.digest(packet) == DIGEST)
    return run.decode(t.verified(), packet, "two", t.selected())
