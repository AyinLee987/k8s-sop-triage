"""R431. Unpack four service and step judgments before joining ticket labels."""

from scripts import registration_order as t
from scripts import ticket_audit_run as reader

h, need = t.h, t.need
DOC = t.DOC.with_name("REGISTRATION_ORDER_RUN.json")
DIGEST = "2777a595a3b6676faa453b0cbf434a4ba4de72611b72ddf421821e31c1f1a0dd"


def collect(root):
    return t.play(root)


def unpack(data):
    manifest = t.verified()
    rows, cost = reader.unpack(manifest, data, t.DIGEST, ("J",))
    choices = {}
    for k in manifest["registrations"]:
        choices[k] = {}
        for arm in "AB":
            pair = []
            for rep in "12":
                row = rows[k + arm + rep]["J"]
                pair.append(
                    None if row is None else {m: row[m] for m in ("service", "wrong")}
                )
            choices[k][arm] = pair
    need(len(choices) * 4 == len(rows) == 68)
    return choices, cost


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST)
    return unpack(data)
