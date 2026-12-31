"""R360. Split the two retained pages, using the R359 service-set criterion."""

from scripts.joint_receipts_score import _arm


def evaluate(votes):
    """Report single-page contrasts even when the joint pattern is inconclusive."""
    if votes.keys() != {f"{a}{i}" for a in "NELA" for i in range(1, 9)}:
        raise ValueError("expected all 32 slots, including failed reads")
    arms = {a: _arm(votes, a) for a in "NELA"}
    exact = {a: row["exact"] for a, row in arms.items()}

    def beats(a, b):
        return all(arms[a]["halves"][i] > arms[b]["halves"][i] for i in (0, 1))

    baseline = (
        all(not row["invalid"] for row in arms.values())
        and exact["A"] >= 6
        and exact["N"] <= 2
        and beats("A", "N")
    )
    recovered = {
        a: not arms[a]["invalid"]
        and exact[a] >= 6
        and beats(a, "N")
        and arms[a]["extra"] <= arms["N"]["extra"]
        for a in ("E", "L")
    }
    if not baseline:
        classification = "baseline_failed"
    elif all(recovered.values()):
        classification = "interchangeable"
    elif recovered["E"] and exact["L"] <= 2 and beats("E", "L"):
        classification = "E_only"
    elif recovered["L"] and exact["E"] <= 2 and beats("L", "E"):
        classification = "L_only"
    elif all(exact[a] <= 2 and beats("A", a) for a in ("E", "L")):
        classification = "joint"
    else:
        classification = "unclassified"

    return {
        "arms": arms,
        "baseline": baseline,
        "recovered": recovered,
        "interaction": (exact["A"] - exact["E"] - exact["L"] + exact["N"]) / 8,
        "delta": {
            a + "_" + b: exact[a] - exact[b] for a, b in ("AN", "EN", "LN", "LE")
        },
        "classification": classification,
        "advance": baseline and any(recovered.values()),
    }
