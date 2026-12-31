"""R411. Look for wrong unchallenged sends or useful dispatches lost by rereading."""

from scripts import dispatch_reread_run as run
from scripts import dispatch_reread_score as scorer
from scripts import shortcut_result as old

h, need = run.h, run.need
DOC = run.DOC.with_name("DISPATCH_REREAD_RESULT.json")
DIGEST = "ffdad51d3e09f8d225179818014b9ee6ace08460d9c50f6a95fddcb9affdf5bb"


def report(rows, picks, usage):
    need(set(picks) == {"R329", "R386"})
    score = {k: scorer.score(rows[k], v) for k, v in picks.items()}
    need(usage["total"] == sum(len(x) for x in picks.values()))
    need(
        usage["valid"] == sum(y is not None for x in picks.values() for y in x.values())
    )
    return {
        "usage": usage,
        "picks": picks,
        "score": score,
        "advance": all(v["advance"] for v in score.values()),
    }


def collect():
    picks, usage = run.verified()
    return {
        "sources": [run.DIGEST, old.DIGEST],
        **report(old.verified()["rows"], picks, usage),
    }


def verified():
    packet = h.get(DOC)
    need(h.digest(packet) == DIGEST and packet == collect())
    return packet


def display(d):
    print(d["usage"], d["advance"])
    for g, s in d["score"].items():
        print(g, s["stop"], len(s["right_send"]), s["wrong_send"])
        for m, v in s["methods"].items():
            print(
                m,
                v["calls"],
                [len(v[x]) for x in ("service", "earliest", "exact")],
                v["vs_b"]["service"],
                v["wrong_send_caught"],
                v["wrong_send_corrected"],
                v["right_send_rejected"],
            )


if __name__ == "__main__":
    display(verified())
