"""Recheck the delayed timing decisions against the sealed A1 choices and old labels."""

from pathlib import Path

from scripts import alert_transfer_result as prior
from scripts import cue_timing_run as run
from scripts import cue_timing_score as score

t, h, need = run.t, run.h, run.need
DOC = t.DOC.with_name("CUE_TIMING_RESULT.json")
DIGEST = "45fc5447879453cba801d35b8acf559d267a1532ae0ae0eb5e3ca789d6d276b0"


def payload():
    answers, cost = run.verified()
    pages = t.verified()["pages"]
    truth = prior.verified()["labels"]
    labels = {k: truth[k]["target"] for k in pages}
    archive = t.arch.verified()["rows"]
    for k, v in pages.items():
        for step, origin in [("first", "first"), ("last", "A1")]:
            need(
                all(
                    archive[k][origin][f] == v[step][f] for f in ("service", "dispatch")
                )
            )
    return {"pages": pages, "labels": labels, "answers": answers}, cost


def collect():
    data, cost = payload()
    return {
        "sources": [t.DIGEST, run.DIGEST, prior.DIGEST],
        "usage": cost,
        "score": score.score(**data),
    }


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and data == collect())
    return data


def render():
    template = (
        Path(__file__).with_name("cue_timing_view.html").read_text(encoding="utf8")
    )
    data, _ = payload()
    for group in data["answers"].values():
        for mark in group.values():
            if mark:
                del mark["sha"]
    text = h.encode(data)
    need(template.count("__DATA__") == 1 and "<" not in text)
    return template.replace("__DATA__", text)


if __name__ == "__main__":
    print(verified()["usage"])
    t.DOC.with_suffix(".html").write_text(render(), encoding="utf8", newline="\n")
