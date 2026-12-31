"""R411. Verify each P answer against that site's original service list."""

from scripts import dispatch_reread as t
from scripts import ticket_audit_run as prior

h, need = t.h, t.need
DOC = t.DOC.with_name("DISPATCH_REREAD_RUN.json")
DIGEST = None


def collect(root):
    return t.play(root)


def decode(plan, packet, stage, groups):
    batch = plan["stages"][stage]
    answers, usage = prior.unpack(batch, packet, h.digest(batch), "P")
    need({key: sorted(p) for key, p in groups.items()} == plan["groups"])
    need(set(answers) == {k for pages in groups.values() for k in pages})
    result = {}
    for name, pages in groups.items():
        result[name] = {}
        for k, page in pages.items():
            answer = answers[k]["P"]
            if answer is not None:
                need(answer["service"] in page["services"])
            result[name][k] = answer["service"] if answer else None
    return result, usage


def verified():
    packet = h.get(DOC)
    need(h.digest(packet) == DIGEST)
    return decode(t.verified(), packet, "one", t.selected())
