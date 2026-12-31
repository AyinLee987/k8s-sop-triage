"""R411. Read the complete repeat only under its own frozen assignment."""

from scripts import dispatch_reread_result as first

h, need, run = first.h, first.need, first.run
t = run.t
DOC = t.DOC.with_name("DISPATCH_REPEAT_RUN.json")
DIGEST = "71b3b5837ba842d9b37e0ad122cd95237ced878b643a0c4f7201c4be794da06b"


def collect(root):
    need(first.verified()["advance"])
    return t.play(root, False, "two")


def verified():
    need(first.verified()["advance"])
    packet = h.get(DOC)
    need(h.digest(packet) == DIGEST)
    return run.decode(t.verified(), packet, "two", t.selected())
