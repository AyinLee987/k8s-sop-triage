"""R390. Verify review replies and compare them against the older labels."""

from pathlib import Path

from scripts import startup_review_run as run
from scripts import startup_review_score as scorer
from scripts import startup_window_result as truth

t, h, need = run.t, run.h, run.need
DOC = t.DOC.with_name("STARTUP_REVIEW_RESULT.json")
DIGEST = "85134a22854375c4d1a2b2e76392372f6257cf8235ca9d9416bd59b3ca5b7b0d"


def payload():
    answers, cost = run.verified()
    pages = t.verified()["pages"]
    labels = truth.verified()["labels"]
    return {
        "pages": pages,
        "answers": answers,
        "labels": {p["case"]: labels[p["case"]] for p in pages.values()},
    }, cost


def details(data):
    pages, answers = data["pages"], data["answers"]

    def changed(a, b):
        keys = [k for k, v in answers.items() if v.get(a) and v.get(b)]
        return {
            "comparable": len(keys),
            **{
                field: sorted(
                    k for k in keys if answers[k][a][field] != answers[k][b][field]
                )
                for field in ("pick", "wrong", "approve")
            },
        }

    return {
        "different_from_last": sorted(
            k for k in answers if pages[k]["real"] != pages[k]["last"]["service"]
        ),
        "swap_same_as_last": sorted(
            k for k in answers if pages[k]["swap"] == pages[k]["last"]["service"]
        ),
        "changes": {a + b: changed(a, b) for a, b in ("AD", "AB", "DB", "AC", "DC")},
    }


def collect():
    data, cost = payload()
    return {
        "source": [t.DIGEST, run.DIGEST, truth.DIGEST],
        "usage": cost,
        "comparisons": details(data),
        "score": scorer.score(**data),
    }


def verified():
    d = h.get(DOC)
    need(h.digest(d) == DIGEST and d == collect())
    return d


def render():
    template = (
        Path(__file__).with_name("startup_review_view.html").read_text(encoding="utf8")
    )
    verified()
    data = payload()[0]
    for group in data["answers"].values():
        for mark in group.values():
            if mark:
                del mark["sha"]
    text = h.encode(data)
    need(template.count("__DATA__") == 1 and "<" not in text)
    return template.replace("__DATA__", text)


if __name__ == "__main__":
    t.DOC.with_suffix(".html").write_text(render(), encoding="utf8", newline="\n")
    print(verified()["usage"])
