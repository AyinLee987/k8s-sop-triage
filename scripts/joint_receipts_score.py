"""R359. Compare joint and separate page removal on one frozen case."""

from collections import Counter

TARGET = "productcatalogservice"
ARMS = "FABNK"


def _histogram(ids):
    return {str(k): n for k, n in sorted(Counter(ids).items())}


def _arm(votes, name):
    slots = [votes[f"{name}{i}"] for i in range(1, 9)]
    valid = [v for v in slots if v is not None]
    for v in valid:
        if not isinstance(v, dict) or any(
            not isinstance(s, str) or not s.strip() or type(ref) is not int or ref <= 0
            for s, ref in v.items()
        ):
            raise ValueError("expected positive integer citations per service")
    exact = [v is not None and v.keys() == {TARGET} for v in slots]
    hits = [v[TARGET] for v in valid if TARGET in v]
    return {
        "valid": len(valid),
        "invalid": len(slots) - len(valid),
        "exact": sum(exact),
        "hit": len(hits),
        "miss": len(valid) - len(hits),
        "empty": sum(not v for v in valid),
        "extra": sum(bool(v.keys() - {TARGET}) for v in valid),
        "extra_items": sum(len(v) for v in valid) - len(hits),
        "halves": [sum(exact[:4]), sum(exact[4:])],
        "refs": _histogram(hits),
        "all_refs": _histogram(ref for v in valid for ref in v.values()),
    }


def evaluate(votes, visible):
    """Use the original slot order and fixed denominator of eight in every arm."""
    if type(visible) is not bool or votes.keys() != {
        f"{a}{i}" for a in ARMS for i in range(1, 9)
    }:
        raise ValueError(
            "expected the visibility flag and 40 slots, including failed reads"
        )
    arms = {a: _arm(votes, a) for a in ARMS}
    exact = {a: row["exact"] for a, row in arms.items()}
    interaction = (exact["F"] - exact["A"] - exact["B"] + exact["N"]) / 8
    gate = {
        "visible": visible,
        "complete": all(not row["invalid"] for row in arms.values()),
        "high": all(exact[a] >= 6 for a in "FABK"),
        "low": exact["N"] <= 2,
        "halves": all(
            arms[a]["halves"][i] > arms["N"]["halves"][i] for a in "ABK" for i in (0, 1)
        ),
        "negative": interaction < 0,
    }
    return {
        "arms": arms,
        "delta": {a + "_N": exact[a] - exact["N"] for a in "ABK"},
        "interaction": interaction,
        "gate": gate,
        "advance": all(gate.values()),
    }
