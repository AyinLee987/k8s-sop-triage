"""R394. Bind each anonymous ballot to its scheduled case, arm and repetition."""

from scripts import cue_timing as t
from scripts import startup_review_run as receipts

h, need = t.h, t.need
DOC = t.DOC.with_name("CUE_TIMING_RUN.json")
DIGEST = "246e295d6295680d396ebefd31425a8f5b473987869b4896e02e48ed7320068e"


def collect(root):
    return t.play(root)


def decode(packet):
    plan = t.verified()
    answers, cost = receipts.unpack(plan, packet, expected_input=t.DIGEST)
    need(cost["total"] == 80 and answers.keys() == plan["pages"].keys())
    for k, group in answers.items():
        expected = {"A1", "B1", "C1", "C2", "D1", "D2"}
        if plan["pages"][k]["conflict"]:
            expected.update(("A2", "B2"))
        need(group.keys() == expected)
    return answers, cost


def verified():
    packet = h.get(DOC)
    need(h.digest(packet) == DIGEST)
    return decode(packet)
