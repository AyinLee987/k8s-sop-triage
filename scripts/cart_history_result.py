"""Offline replay for the paired GetCart history replacement."""

from scripts import cart_history_run as run

h = run.h
DOC = run.DOC.with_name("CART_HISTORY_RESULT.json")
DIGEST = "4ac3cbbfe20544e4dab477805e74203a6bd850bde38c84e61ac78b7485668a2d"


def collect():
    return {"input": run.DIGEST, **run.analyze(run.verified())}


def verified():
    d = h.get(DOC)
    run.need(h.digest(d) == DIGEST and d == collect())
    return d


if __name__ == "__main__":
    d = verified()
    print(d["cost"], d["results"]["changes"], d["results"]["totals"])
