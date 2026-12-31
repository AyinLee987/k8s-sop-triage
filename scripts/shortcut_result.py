"""R410. Replay a deterministic third opinion only on the observed decision paths."""

from pathlib import Path

from scripts import harness_session as h
from scripts import shortcut_score as scorer
from scripts import shortcut_sources as source

DOC = Path(__file__).resolve().parents[1] / "docs" / "SHORTCUT_RESULT.json"
DIGEST = "c2fa051cee9c1805e514fbcaa7c13c017db070f9b5cb21bc89acc88fb199b63f"


def collect():
    rows = source.collect()
    scores = {k: scorer.score(v, k == "R405") for k, v in rows.items()}
    for name, size, changes in [("R405", 70, 17), ("R329", 90, 25), ("R386", 12, 5)]:
        scorer.need(
            len(rows[name]) == size and len(scores[name]["changed"]["ids"]) == changes
        )
    scorer.need(len(scores["R405"]["both"]["ids"]) == 7)
    gates = {k: all(s["gate"].values()) for k, s in scores.items()}
    return {
        "sources": source.sources(),
        "rows": rows,
        "scores": scores,
        "gate": gates,
        "passed": all(gates.values()),
    }


def verified():
    packet = h.get(DOC)
    scorer.need(h.digest(packet) == DIGEST and packet == collect())
    return packet


if __name__ == "__main__":
    d = verified()
    print(d["gate"], d["passed"])
    for name, s in d["scores"].items():
        print(name, s["gate"], s["direct_both"], s["right_send"], s["wrong_send"])
        for g in ("changed", "trigger", "same", "both"):
            print(
                g,
                len(s[g]["ids"]),
                {
                    m: [
                        len(v[x])
                        for x in (
                            "service",
                            "earliest",
                            "exact",
                            "fortuitous_both",
                            "missing",
                            "wrong_send_missed",
                            "right_send_rejected",
                        )
                    ]
                    for m, v in s[g]["methods"].items()
                },
            )
        for p, values in s["diffs"].items():
            print(p, values["H_" + p])
