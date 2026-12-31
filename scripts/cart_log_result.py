"""R426. Public rollup; read back both CLI decisions before interpreting errors."""

from scripts import cart_log_run as run

h, p = run.h, run.p
DOC = p.DOC.with_name("CART_LOG_RESULT.json")
DIGEST = "d6005b690d629bac8d4019dc7ee7f1c55b5844551fa1e66d27d71aa8658120a1"


def collect():
    packet = run.verified()
    data = run.analyze(packet)
    return {"input": run.DIGEST, **data}


def verified():
    data = h.get(DOC)
    p.need(h.digest(data) == DIGEST and data == collect())
    return data


if __name__ == "__main__":
    d = verified()
    print(d["cost"], d["score"]["original"], d["score"]["late"], d["score"]["repeated"])
