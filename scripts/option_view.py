"""R330. Publish only the five short service choices, reader votes and paired reviews."""

from pathlib import Path

from scripts import option_result as scoring

h, need, score = scoring.h, scoring.need, scoring.score
TEMPLATE = Path(__file__).with_suffix(".html")
PAGE = scoring.DOC.with_suffix(".html")
TOKEN = "<!--DATA-->"
FIELDS = ("service", "dispatch", "mention", "claim")


def _reviews(checks, selection):
    chosen = set(map(tuple, selection))
    need(len(chosen) == len(selection))
    reviews = {}
    for item in checks:
        pair = item["review"]
        if pair is None:
            continue
        key = item["case"], item["origin"]
        need(key not in reviews and set(pair) == set(score.REVIEWS))
        reviews[key] = {
            arm: None if pair[arm] is None else {k: pair[arm][k] for k in FIELDS}
            for arm in score.REVIEWS
        }
    need(reviews.keys() == chosen)
    return reviews


def _verify(cases, totals):
    for origin in score.ORIGINS:
        expected = totals["sources"][origin]
        items = [
            (case["target"], case["entries"][origin])
            for case in cases.values()
            if case["entries"][origin] is not None
        ]
        selected = [(t, r) for t, r in items if r["review"] is not None]
        counts = {
            "n": len(cases),
            "missing": len(cases) - len(items),
            "hits": sum(r["service"] == t for t, r in items),
            "wrong_send": sum(
                r["dispatch"] == "send" and r["service"] != t for t, r in items
            ),
            "eligible": sum(r["eligible"] for _, r in items),
            "reviewed": len(selected),
        }
        need(all(expected[key] == n for key, n in counts.items()))
        for arm in score.REVIEWS:
            # Selected slots with no review keep the old service for scoring.
            replies = [(t, r, r["review"][arm]) for t, r in selected]
            stats = expected["selected"][arm]
            need(len(replies) == stats["n"])
            need(sum(x is None for _, _, x in replies) == stats["missing"])
            need(sum((x or r)["service"] == t for t, r, x in replies) == stats["hits"])
            need(
                sum(
                    x is not None and x["dispatch"] == "send" and x["service"] != t
                    for t, _, x in replies
                )
                == stats["raw"]["wrong_send"]
            )


def project(rows, truth, result, selection):
    need(rows.keys() == truth.keys() == {f"q{i:03}" for i in range(1, 91)})
    reviews = _reviews(result["checks"], selection)
    cases = {}
    for k in sorted(rows):
        group = rows[k]
        need(group.keys() == set(score.ORIGINS))
        entries = {}
        for origin in score.ORIGINS:
            record = group[origin]
            pair = reviews.pop((k, origin), None)
            eligible = bool(score.eligible(record))
            need(pair is None or eligible)
            entries[origin] = (
                None
                if record is None
                else {
                    **{name: record[name] for name in FIELDS},
                    "votes": list(record["votes"]),
                    "eligible": eligible,
                    "review": pair,
                }
            )
        cases[k] = {
            "target": truth[k]["service"],
            "known": k in score.KNOWN,
            "entries": entries,
        }
    need(not reviews)
    _verify(cases, result["score"]["all"])
    return {"cases": cases}


def frames():
    result = scoring.verified()
    plan, rows = scoring.f.verified()
    previous = h.get(scoring.queue_score.DOC)
    need(h.digest(previous) == scoring.queue_score.DIGEST)
    return project(rows, previous["truth"], result, plan["selection"])


def render(obj):
    template = TEMPLATE.read_text(encoding="utf8")
    need(template.count(TOKEN) == 1 and obj)
    return template.replace(TOKEN, h.encode(obj).replace("<", r"\u003c"))


if __name__ == "__main__":
    PAGE.write_text(render(frames()), encoding="utf8", newline="\n")
