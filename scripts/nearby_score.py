"""R321. Compare within-line and adjacent spans with the same-sentence control."""

from __future__ import annotations

import re
from collections import Counter

from scripts import nic_workorder_score as old
from scripts import routing_score as study
from scripts import routing_text as terms

h, need = study.h, study.need
LOCK = study.DOC.with_name("NEARBY_INPUT.json")
DOC = study.DOC.with_name("NEARBY.json")
INPUT = "22a97779bbbbc3af808b69561e0e215d5843c22c7f16e389f62f36363cc1017c"
DIGEST = "9b65b38ba3987898b4f0c5121939c7f1ff5e58e37df9e1df9a6a5c068311bdde"
CATALOG = r"(?:商品|产品)?目录|(?<![a-z0-9])(?:product[-_ ]?)?catalog(?:[-_ ]?(?:service|svc))?(?![a-z0-9])"
COLUMNS = ("same", "fallback", "line", "previous")
RULES = ("term", "stance")
POS = ("endpoint", "path")


def affirmations(content):
    """Apply the R320 clause filter only to the fragment making the claim."""
    if re.search(terms.QUESTION, content) or re.search(
        terms.ALTERNATIVES, content, terms.FLAGS
    ):
        return set()
    result = set()
    for clause in re.split(terms.CLAUSE, content):
        if re.search(terms.AFFIRM, clause, terms.FLAGS) and not re.search(
            terms.REJECT, clause, terms.FLAGS
        ):
            sides = terms._directions(clause)
            if len(sides) == 1:
                result.add(sides[0])
    return result


def features(parts, service):
    result = {
        "segments": len(parts),
        "digest": h.digest(parts),
        "names": [],
        "bounds": [],
        "line_breaks": [],
        **{side: {k: [] for k in RULES} for side in terms.TERMS},
    }
    for i, (source, line, raw) in enumerate(parts, 1):
        if i == 1 or source != parts[i - 2][0]:
            result["bounds"].append(i)
        if i == 1 or (source, line) != tuple(parts[i - 2][:2]):
            result["line_breaks"].append(i)
        if re.search(service, raw, terms.FLAGS):
            result["names"].append(i)
        selected = affirmations(raw)
        for side in terms._directions(raw):
            result[side]["term"].append(i)
            if side in selected:
                result[side]["stance"].append(i)
    return result


def predict(row, side, rule):
    """Return the fragment with the mechanism word, never the preceding name."""
    n = row["segments"]
    starts, bounds, names, pool, affirm = (
        row["line_breaks"],
        row["bounds"],
        row["names"],
        row[side]["term"],
        row[side]["stance"],
    )
    for arr in (starts, bounds, names, pool, affirm):
        need(
            sorted(set(arr)) == arr and all(type(j) is int and 1 <= j <= n for j in arr)
        )
    need(
        starts and bounds and starts[0] == bounds[0] == 1 and set(bounds) <= set(starts)
    )
    need(set(affirm) <= set(pool))
    answers = {k: 0 for k in COLUMNS}
    named = False
    for j in range(1, n + 1):
        if j in starts:
            named = False
        named |= j in names
        if j not in row[side][rule]:
            continue
        if j in names:
            answers["same"] = answers["same"] or j
        if named:
            answers["line"] = answers["line"] or j
        if j in names or (j not in bounds and j - 1 in names):
            answers["previous"] = answers["previous"] or j
    answers["fallback"] = answers["same"] or answers["previous"]
    return answers


def signature():
    return h.digest([study.DIGEST, old.DIGEST, terms.rules(), CATALOG, COLUMNS, RULES])


def collect(root):
    from scripts import nearby_catalog as catalog

    current = study.s.load_inputs()["records"]
    reports = study.s.archive.recover(root)
    newer = {}
    for k, v in current.items():
        if not k.startswith("318-"):
            continue
        parts = terms.segments(reports[k]["report"], reports[k]["notes"])
        row = features(parts, terms.SERVICE)
        need(row["digest"] == v["digest"] and terms.cheap(parts) == v["cheap"])
        newer[k] = row
    history = {}
    for k, v in catalog.recover(root).items():
        parts = v["parts"]
        history[k] = {
            **{field: v[field] for field in ("case", "stance", "quotes")},
            "page": features(parts, CATALOG),
        }
    return {"signature": signature(), "current": newer, "history": history}


def inputs():
    d = h.get(LOCK)
    need(h.digest(d) == INPUT and d["signature"] == signature())
    return d


def current(d, rule, rows, originals):
    need(len(rows) == 18 and d.keys() == rows.keys())
    out = {}
    for k, entry in rows.items():
        row = d[k]
        src = originals[k]
        need(src["digest"] == row["digest"] and row["segments"] == len(src["offsets"]))
        hits = {side: predict(row, side, rule) for side in terms.TERMS}
        for side, v in hits.items():
            need(
                v["same"] == src["cheap"][side]["both" if rule == "term" else "stance"]
            )
        if not entry["signal"]:
            out[k] = {"group": "no_window"}
            continue
        pos, neg = entry["signal"], entry["opposite"]
        goal = neg if entry["alert"] else pos
        index = entry["reference"][goal]
        out[k] = {
            "group": "triggered" if entry["alert"] else "control",
            "direction": goal,
            "target": index,
            "points": hits[goal],
            "opposite": hits[neg],
            "opposite_ref": entry["reference"][neg],
        }
    return out


def delta(v):
    return {
        place: [k for k, row in v.items() if row["same"] != row[place]]
        for place in COLUMNS
    }


def handoff(records):
    bad = {k: v for k, v in records.items() if v["group"] == "triggered"}
    good = {k: v for k, v in records.items() if v["group"] == "control"}
    need(len(bad) == 5 and len(good) == 10)

    def exact(rows, column):
        return [
            k
            for k, r in rows.items()
            if r["points"][column] and r["points"][column] == r["target"]
        ]

    return {
        m: {
            "bad": exact(bad, m),
            "good": exact(good, m),
            "good_known": [
                k
                for k, v in good.items()
                if type(v["target"]) is int and v["target"] > 0
            ],
            "opposite": [k for k, v in good.items() if v["opposite"][m]],
            "opposite_absent": [
                k
                for k, v in good.items()
                if v["opposite"][m] and v["opposite_ref"] == 0
            ],
            "new_opposite": [
                k
                for k, v in good.items()
                if v["opposite"][m] and not v["opposite"]["same"]
            ],
            "changed": delta({k: v["points"] for k, v in {**bad, **good}.items()})[m],
            "different_opposite": delta({k: v["opposite"] for k, v in good.items()})[m],
        }
        for m in COLUMNS
    }


def historic(data, rule):
    archive = old.check()["trial"]
    pairs = old.pairings(archive)
    design = old.w.design()
    need(data.keys() == design.keys() == pairs.keys() and len(data) == 48)
    rows = {}
    for k, v in data.items():
        need(v["case"] == design[k][0][:4])
        labels = [t["scope"][0] if t else "missing" for t in pairs[k]]
        need(labels == [t["scope"] for t in v["quotes"]])
        if len(set(labels)) == 1:
            need(v["stance"] == labels[0])
        else:
            need(v["stance"] in ("disputed", "missing", "unverified"))
        for t in v["quotes"]:
            ids = t["hits"]
            need(
                sorted(set(ids)) == ids
                and all(1 <= i <= v["page"]["segments"] for i in ids)
            )
            need(not t["tail"] or not ids)
        cols = predict(v["page"], "network", rule)
        rows[k] = {
            "case": v["case"],
            "stance": v["stance"],
            "points": cols,
            "overlap": {
                m: sum(i in q["hits"] for q in v["quotes"]) for m, i in cols.items()
            },
            "only_list": sum(q["tail"] for q in v["quotes"]),
        }
    return rows


def catalog(rows, case):
    focus = {k: v for k, v in rows.items() if v["case"] == case}
    need(len(focus) == 24)
    changes = delta({k: v["points"] for k, v in focus.items()})

    def counts(items):
        return dict(sorted(Counter(v["stance"] for v in items).items()))

    return {
        "all": counts(focus.values()),
        "only_list": sum(v["only_list"] for v in focus.values()),
        "methods": {
            c: {
                "selected": counts(v for v in focus.values() if v["points"][c]),
                "positive_both": [
                    k
                    for k, v in focus.items()
                    if v["stance"] in POS and v["overlap"][c] == 2
                ],
                "new_burden": [
                    k
                    for k, v in focus.items()
                    if v["stance"] not in POS
                    and v["points"][c]
                    and not v["points"]["same"]
                ],
                "changed": changes[c],
                "overlap": [
                    sum(v["overlap"][c] == i for v in focus.values() if v["points"][c])
                    for i in range(3)
                ],
            }
            for c in COLUMNS
        },
    }


def retain(handoff, history, name):
    now = handoff[name]
    return (
        len(now["bad"]) == 5
        and len(now["good"]) >= len(handoff["same"]["good"])
        and not now["new_opposite"]
        and all(
            len(x["methods"][name]["positive_both"])
            >= len(x["methods"]["same"]["positive_both"])
            and not x["methods"][name]["new_burden"]
            for x in history.values()
        )
    )


def score(inputs):
    originals = study.s.load_inputs()["records"]
    refs = study.verified()["reports"]
    result = {}
    for rule in RULES:
        active = current(inputs["current"], rule, refs, originals)
        by_method = handoff(active)
        archive = historic(inputs["history"], rule)
        back = {k: catalog(archive, k) for k in ("FL04", "FL09")}
        result[rule] = {
            "current": active,
            "by_method": by_method,
            "archive": archive,
            "back": back,
            "retain": [c for c in COLUMNS[1:] if retain(by_method, back, c)],
        }
    return {"input": INPUT, "results": result}


def verified():
    o = h.get(DOC)
    need(h.digest(o) == DIGEST and score(inputs()) == o)
    return o["results"]


if __name__ == "__main__":
    print({k: v["retain"] for k, v in verified().items()})
