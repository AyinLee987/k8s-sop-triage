"""R332. Publish masked choices and reader votes, with no original explanations."""

from pathlib import Path

from scripts import enum_result as scoring

h, need, score = scoring.h, scoring.need, scoring.analysis
TEMPLATE = Path(__file__).with_suffix(".html")
PAGE = scoring.DOC.with_suffix(".html")
TOKEN = "<!--DATA-->"


def _choice(row):
    if row is None:
        return None
    return {"service": row["service"], "dispatch": row["dispatch"]}


def _verify(cases, totals):
    hits = {}
    for arm in score.ARMS:
        entries = {
            k: v["entries"][arm]
            for k, v in cases.items()
            if v["entries"][arm] is not None
        }
        hits[arm] = {
            k for k, r in entries.items() if r["service"] == cases[k]["target"]
        }
        conflict = [
            k
            for k, r in entries.items()
            if r["service"] is not None
            and r["votes"][0]
            and r["votes"][0] == r["votes"][1] != r["service"]
        ]
        expected = totals["sources"][arm]
        counts = {
            "n": len(cases),
            "hits": len(hits[arm]),
            "wrong_send": sum(
                r["dispatch"] == "send" and k not in hits[arm]
                for k, r in entries.items()
            ),
            "missing": len(cases) - len(entries),
            "invalid": sum(r["service"] is None for r in entries.values()),
            "conflict": len(conflict),
            "conflict_cases": conflict,
        }
        need(all(expected[key] == value for key, value in counts.items()))

    for i in ("1", "2"):
        a, b = hits["A" + i], hits["B" + i]
        expected = totals["rounds"][i]
        for name, changes in (("gain", b - a), ("loss", a - b)):
            need(
                expected[name] == len(changes)
                and expected[name + "_cases"] == sorted(changes)
            )


def project(rows, truth, initial, totals):
    need(rows.keys() == truth.keys() == initial.keys() == score.CASES)
    cases = {}
    for k in sorted(rows):
        need(rows[k].keys() == set(score.ARMS))
        entries = {}
        for arm in score.ARMS:
            row = rows[k][arm]
            entries[arm] = (
                None if row is None else {**_choice(row), "votes": list(row["votes"])}
            )
        cases[k] = {
            "target": truth[k]["service"],
            "known": k in score.KNOWN,
            "first": _choice(initial[k]),
            "entries": entries,
        }
    _verify(cases, totals)
    return {"cases": cases}


def frames():
    totals = scoring.verified()["score"]["all"]
    current, previous = h.get(scoring.DOC), h.get(scoring.previous.DOC)
    need(
        h.digest(current) == scoring.DIGEST
        and h.digest(previous) == scoring.previous.DIGEST
    )
    obj, records = scoring.p.verified()
    rows = scoring.p.link(
        obj, current["read"]["part"], records, scoring.e.verified()["services"]
    )
    initial, _ = scoring.s.selection(scoring.s.inputs(), scoring.s.verified()["first"])
    return project(rows, previous["truth"], initial, totals)


def render(obj):
    template = TEMPLATE.read_text(encoding="utf8")
    need(template.count(TOKEN) == 1 and obj)
    return template.replace(TOKEN, h.encode(obj).replace("<", r"\u003c"))


if __name__ == "__main__":
    PAGE.write_text(render(frames()), encoding="utf8", newline="\n")
