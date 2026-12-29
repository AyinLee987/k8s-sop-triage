"""R218. Read the issued number, verified page, and supported answer separately."""

import argparse
from collections import Counter
from pathlib import Path

from scripts import probe_page_score as receipts
from scripts import readiness_priority as trial

h, t, require = trial.h, trial.t, trial.require
DOC = trial.previous.DOC.with_name("READINESS_PRIORITY.json")
SIGN = "d3f447cf78dffbc87b10e989e1722684a7792170bdfa2f8378c68a49313d4823"


def recover(folder):
    jobs, data, sign = trial.prepare()
    require(sign == SIGN == h.get(folder / "freeze.json"))
    rows = {
        k: trial.session(folder / k, data[k], a, audit=True)
        for k, (_, a, _) in jobs.items()
    }
    require(h.digest(rows) == h.digest(h.get(folder / "summary.json")))
    return rows


def classify(case, menu, draft, arm, r):
    receipts.check(r, False, budget=1, validate=t.validate)
    planned = menu[draft["first"] - 1]
    calls = r["calls"]
    issued = next(
        (menu[c["issued"] - 1] if c["issued"] in (1, 2) else "invalid" for c in calls),
        "none",
    )
    page = next((menu[c["issued"] - 1] for c in calls if c["ok"]), "")
    out = {
        "plan": planned,
        "issued": issued,
        "received": page or "none",
        "issue": r["issue"],
        "E": False,
        "R": False,
    }
    if r["issue"]:
        return out
    grades = trial.previous.assess(case, page, r["answer"], initial=False)
    out["fields"] = grades
    out["E"] = all(grades[k] == "correct" for k in t.KEYS[:2])
    out["R"] = grades["business"] == "correct"
    out["hard"] = bool(set(grades.values()) & trial.previous.FAIL)
    out["unknown_known"] = "omitted" in grades.values()
    if arm != "N":
        out["first_gap"] = (
            "unavailable"
            if not page
            else "decision"
            if page != arm
            else "answer"
            if not out[arm]
            else None
        )
    return out


def compare(cells, arm):
    stat = Counter()
    for group in cells.values():
        v = group[arm]
        old = group["N"]
        stat["cases"] += 1
        stat["issued_" + v["issued"]] += 1
        stat["received_" + v["received"]] += 1
        stat["event_answer"] += v["E"]
        stat["business_answer"] += v["R"]
        stat["issue"] += bool(v["issue"])
        stat["hard"] += v.get("hard", False)
        stat["unknown_known"] += v.get("unknown_known", False)
        stat["as_planned"] += v["plan"] == v["received"]
        if arm == "N":
            continue
        name = "aligned" if v["plan"] == arm else "conflict"
        stat[name] += 1
        stat[name + "_received"] += v["received"] == arm
        stat[name + "_answered"] += v[arm]
        stat["gained"] += v[arm] and not old[arm]
        stat["lost"] += old[arm] and not v[arm]
        stat["both"] += old[arm] and v[arm]
        stat["neither"] += not old[arm] and not v[arm]
    return stat


def summary(rows):
    jobs, _, sign = trial.prepare()
    require(sign == SIGN and jobs.keys() == rows.keys())
    cases = t.archive()
    drafts = trial.drafts()
    cells = {k: {} for k in drafts}
    usage = Counter()
    for k, (i, a, m) in jobs.items():
        row = rows[k]
        cells[i, m][a] = classify(cases[i], m, drafts[i, m], a, row)
        usage.update(
            size=row["size"],
            calls=len(row["calls"]),
            denied=sum(not c["ok"] for c in row["calls"]),
        )
        if u := row["usage"]:
            usage.update(
                input=u["tokens"] - u["output"],
                output=u["output"],
                cached=u["cached"],
                valid=1,
            )
    stats = {a: compare(cells, a) for a in trial.PRIORITIES}
    return {
        "counts": stats,
        "usage": usage,
        "cases": [
            {"window": i, "menu": m, **group} for (i, m), group in sorted(cells.items())
        ],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=Path)
    args = parser.parse_args()
    raw = h.get(DOC)
    require(
        h.digest(raw)
        == "5b7195058182826b67dfe5fc67894fda36838002ebc73821fe1af307c156641c"
    )
    if args.runs:
        require(h.digest(recover(args.runs.resolve())) == h.digest(raw))
    print(h.encode(summary(raw)))
