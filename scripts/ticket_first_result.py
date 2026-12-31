"""R405. Reveal the disjoint service labels only after every first session is locked."""

import re

from scripts import ticket_first_run as run
from scripts import ticket_first_score as scorer

t, h, need = run.t, run.h, run.need
prefix = t.prefix
DOC = t.DOC.with_name("TICKET_FIRST_RESULT.json")
DIGEST = "28dfaa9a35b464e1625b2ad32c179f7e8cd7a560491e7f3d8dedce39271193f4"


def labels(data):
    reader = prefix.tt.Reader()
    # Only fetch the small, pinned metadata table, never another raw incident.
    reader.remaining = 1024 * 1024
    names, index = prefix.load_index(reader, ["root_cause_service", "fault"])
    need(h.digest(names) == data["order"])
    return {
        k: {"service": index.at[v, "root_cause_service"], "fault": index.at[v, "fault"]}
        for k, v in names.items()
    }


def report(data, choices, usage, truth):
    need(
        all(
            prefix.tt.SERVICE.fullmatch(v["service"])
            and re.fullmatch("[a-z0-9_-]+", v["fault"])
            for v in truth.values()
        )
    )
    score = scorer.score(choices, truth, data["pages"], data["services"])
    need(score["valid"] == usage["valid"] and score["eligible"] == usage["total"])
    return {
        "sources": [run.DIGEST, prefix.DIGEST],
        "labels": truth,
        "usage": usage,
        "score": score,
    }


def collect():
    answers, usage = run.verified()
    data = prefix.verified()
    return report(data, answers, usage, labels(data))


def verified():
    d = h.get(DOC)
    need(h.digest(d) == DIGEST)
    need(d == report(prefix.verified(), *run.verified(), d["labels"]))
    return d


if __name__ == "__main__":
    d = verified()
    print(d["usage"])
    for k in ("all", "send", "hold", "outside", "missing", "advance", "send_eligible"):
        print(k, d["score"][k])
