"""R334. Render one offline packet showing observations, advice and original choices."""

from pathlib import Path

from scripts import path_result as r

TEMPLATE = Path(__file__).with_suffix(".html")
PAGE = r.DOC.with_suffix(".html")
TOKEN = "__PATH_DATA__"


def frames():
    doc = r.verified()
    rows = r.previous.a.verified()["rows"]
    truth = r.previous.a.truth()
    paired = r.p.verified()
    summaries = r.b.verified()
    output = {}
    for k, group in rows.items():
        raw = paired[k]["normalized"]
        record = r.e.evidence(summaries[k]["normalized"], raw)
        panel = r.e.panel(raw)
        lookup = {(w, a, b, op): tail for w, a, b, op, *tail in raw["pairs"]}
        pairs = []
        for a, b, op, state in panel["edges"]:
            # before/after count, median parent, child, within-pair difference, negatives
            pairs.append(
                [a, b, op, state, *[lookup.get((w, a, b, op)) for w in (0, 1)]]
            )
        output[k] = {
            "pairs": pairs,
            "target": truth[k],
            "suggestion": record["suggestion"],
            "decisions": {s: [z["service"], z["dispatch"]] for s, z in group.items()},
            "summary": record["B"],
        }
    impact = doc["modes"]["normalized"]["advice"]["all"]
    r.need(
        len(output) == impact["all"]
        and sum(z["suggestion"]["service"] is not None for z in output.values())
        == impact["issued"]
    )
    return output


def render(data):
    template = TEMPLATE.read_text(encoding="utf-8")
    r.need(template.count(TOKEN) == 1 and data)
    return template.replace(TOKEN, r.h.encode(data).replace("<", r"\u003c"))


if __name__ == "__main__":
    PAGE.write_text(render(frames()), encoding="utf8", newline="\n")
