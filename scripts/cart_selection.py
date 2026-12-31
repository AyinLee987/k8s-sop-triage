"""R379. Lock the HTTP-only operations shown at handoff before joining RPCs."""

from scripts import cart_switch_bounds as b

h, need = b.h, b.need
DOC = b.DOC.with_name("CART_SELECTION.json")
DIGEST = "a0e0ca09b8ac4f4fcb2495195235926948795eec4b720e7d36e33d4d9f859e88"
METHODS = {
    "whole": (2, 2),
    "mixed": (2, 0),
    "post": (0, 0),
    "get": (1, 1),
    "separate": (0, 1),
}


def pick(triples):
    need(len(triples) == 24)
    for values in triples:
        need(len(values) == 3 and all(type(x) is int and x > 0 for x in values))
        need(sum(values[:2]) == values[2])
    selections = {}
    for key, cols in METHODS.items():
        taken = []
        for col in cols:
            taken.append(
                max(
                    (i for i in range(1, 25) if i not in taken),
                    key=lambda i: triples[i - 1][col],
                )
            )
        selections[key] = taken
    return selections


def collect():
    obj = h.get(b.DOC)
    need(h.digest(obj) == b.DIGEST and len(obj["observations"]) == 192)
    http = [v[:3] for v in obj["observations"]]
    return {
        "source": b.DIGEST,
        "http": h.digest(http),
        "windows": [pick(http[i : i + 24]) for i in range(0, 192, 24)],
    }


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and data == collect())
    return data["windows"]
