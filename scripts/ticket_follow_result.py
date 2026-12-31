"""R405. Check A and B against repeated unseen and metric-only controls."""

from scripts import ticket_follow_run as run
from scripts import ticket_follow_score as scorer
from scripts import ticket_follow_view as view

t, h, need = run.t, run.h, run.need
traces = t.traces
DOC = t.DOC.with_name("TICKET_FOLLOW_RESULT.json")
DIGEST = "d5d511c1a13539824d204847159aa1486454313f5a6b98c88f6633316471c27c"


def collect():
    replies, usage = run.verified()
    labels = traces.first.verified()["labels"]
    choices, _ = traces.first.run.verified()
    info = traces.verified()
    names = t.t.prefix.verified()["services"]
    emitters = {k: v["emitter"] for k, v in info.items() if v["eligible"]}
    control = traces.eligibility()
    need(control["advance"] and set(control["eligible"]) == set(replies))
    report = scorer.score(choices, replies, labels, names, emitters)
    need(sum(x["n"] for x in report["arms"].values()) == usage["valid"])
    return {
        "sources": [traces.first.DIGEST, traces.DIGEST, run.DIGEST],
        "usage": usage,
        "score": report,
    }


def verified():
    d = h.get(DOC)
    need(h.digest(d) == DIGEST and d == collect())
    return d


def render():
    return view.render(traces.verified(), run.verified()[0])


if __name__ == "__main__":
    print(verified()["usage"])
    t.DOC.with_suffix(".html").write_text(render(), encoding="utf8", newline="\n")
