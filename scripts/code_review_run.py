"""R406. A strict session ledger for first decisions with no label access."""

from scripts import code_review_first as t
from scripts import handoff_first_run as prior

h, need = t.h, t.need
DOC = t.DOC.with_name("CODE_REVIEW_RUN.json")
DIGEST = "cf66ee6af6f88959abc16ae51a52de9a736ca1fd5578c2e958269478017c3300"


def collect(root):
    return t.play(root)


def decode(plan, data):
    rows, usage = prior.unpack(plan, data, t.DIGEST)
    need(
        len(rows) == usage["total"]
        and all(v.keys() == {"first"} for v in rows.values())
    )
    return {k: v["first"] for k, v in rows.items()}, usage


def verified():
    packet = h.get(DOC)
    need(h.digest(packet) == DIGEST)
    return decode(t.verified(), packet)
