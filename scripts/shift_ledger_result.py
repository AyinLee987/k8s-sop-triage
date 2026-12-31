"""R418. Reconstruct the exact prior public note and score all fifteen registrations."""

from scripts import shift_ledger as t
from scripts import shift_note_score as scoring

h, need = t.h, t.need
DOC = t.DOC.with_name("SHIFT_LEDGER_RESULT.json")
DIGEST = "37ecad857b34321d63e309c792fc531c08cee26acca6d89a9d42b81af1d61151"


def rubric(cases):
    refs = t.stream.verified()["days"]
    tally = {}
    for k, v in cases.items():
        ch = t.stream.unfold(refs[v["day"]]["5"])
        rows = v["series"]
        checks = [z[-1][0] for z in rows]
        shadow = t.stream.replay(ch, checks)["handoffs"]
        tally[k] = []
        for sample, tick in zip(rows, checks, strict=True):
            expected, reason = scoring.expected(sample)
            now = shadow[str(tick)]["now"]
            prior = shadow[str(tick)]["history"]
            need(
                expected
                == {
                    "status": ("current" if now else "past" if prior else "omit"),
                    "db": prior[2] if prior else "none",
                    "minute": str(prior[1]) if prior else "none",
                    "claim": "unknown",
                }
            )
            tally[k].append(reason)
    return tally


def calculate(packet):
    plan = t.verified()
    parts = packet["parts"]
    rebuilt, answers = t.sequence(plan, lambda j, _: parts[j])
    need(rebuilt == packet)
    cases = plan["cases"]
    distribution = rubric(cases)
    verdict = scoring.score({k: v["series"] for k, v in cases.items()}, answers)
    for k, v in verdict["cases"].items():
        need([row["reason"] for row in v["steps"]] == distribution[k])
    rows = [x["records"][j] for j, x in sorted(parts.items())]
    total = [sum(counts) for counts in zip(*(r["usage"] for r in rows), strict=True)]
    cost = {
        "calls": len(rows),
        "seconds": round(sum(r["time"] for r in rows), 3),
        "input": total[0],
        "output": total[1],
        "cached": total[2],
    }
    return {"source": t.DIGEST, "run": packet, "score": verdict, "cost": cost}


def collect(root):
    return calculate(t.play(root))


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and calculate(data["run"]) == data)
    return data


if __name__ == "__main__":
    d = verified()
    print(d["cost"], d["score"]["total"])
    print(d["score"]["by_reason"])
    print({k: v["first_error"] for k, v in d["score"]["cases"].items()})
