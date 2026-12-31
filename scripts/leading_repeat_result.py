"""R409. Score both paired positions across all eight independent reads."""

from scripts import leading_repeat_run as run

h, need, prior = run.h, run.need, run.prior
DOC = run.DOC.with_name("LEADING_REPEAT_RESULT.json")
DIGEST = None


def report(one, usage, two, other):
    packet = prior.report(one, usage, two)
    s = packet["score"]
    need(s["advance"])
    need(other["total"] == 4 * len(two))
    need(
        other["valid"]
        == other["total"] - sum(len(s["missing"][a + "2"]) for a in run.t.ARMS)
    )
    packet["sources"] += [prior.DIGEST, run.DIGEST]
    packet["usage"] = {"one": usage, "two": other}
    return packet


def collect():
    return report(*prior.run.verified(), *run.verified())


def verified():
    packet = h.get(DOC)
    need(h.digest(packet) == DIGEST and packet == collect())
    return packet


if __name__ == "__main__":
    d = verified()
    s = d["score"]
    print(d["usage"], s["missing"])
    print(s["final_gate"], s["passed"])
    print(s["main"])
    print(s["repeat"])
