"""R228. Join independent report readings with simulated evidence losses, without editing reports."""

from __future__ import annotations

import csv
from collections import Counter

from scripts import monitor_first_gap as gap

h, need = gap.h, gap.need
DOC = gap.trial.ROOT / "MONITOR_CLAIMS.json"
DIGEST = "c2b96b6a24edc6c53446dfed8eb14e6b0eb4f0e4afd921ecbb198eb694b4a7e2"


def historical():
    source = gap.trial.ROOT / "SCOPE_CLAIMS.csv"
    lines = source.read_text(encoding="utf-8-sig").splitlines()
    rows = [r for r in csv.DictReader(lines) if int(r["terminal"])]
    table = {r["run"]: r for r in rows}
    need(len(rows) == len(table) == 24)
    need(
        h.digest(table)
        == "2f518e3e36803e27c85c19e59538a9ec3281f9b619600b13ee52bad10c6d64b8"
    )
    return table


def compare(first, last):
    early = first["gap"]
    raw, compressed = last["states"][-1][1:], last["states"][0][1:]
    need(all(0 <= x <= y for x, y in zip(compressed, raw, strict=True)))
    hidden = not max(compressed) and max(raw) > 0
    return {
        "first_gap": bool(early),
        "early_silent": bool(
            early
            and not max(early["states"][0][1:])
            and max(early["states"][-1][1:]) > 0
        ),
        "raw_conflict": bool(max(raw)),
        "gap": compressed != raw,
        "hidden": hidden,
        "understated": not hidden and compressed != raw,
        "recovered": bool(early and compressed == raw),
    }


def classify(bits, grades, numeric):
    """DD means potential linkage only. A contradiction needs the cited subset."""
    need(len(grades) == 2 and all(g in {"D", "B", "P", "O", "U"} for g in grades))
    positive = grades == "DD"
    strong = "D" in grades or "B" in grades
    if numeric is not None:
        need(
            positive
            and numeric["selected"] > 0
            and 0 <= numeric["minimum"] <= numeric["selected"]
        )
        need(not numeric["minimum"] or bits["raw_conflict"])
    return {
        **bits,
        "direct": positive,
        "discordant": grades[0] != grades[1],
        "unreadable": "U" in grades,
        "direct_gap": positive and bits["gap"],
        "direct_hidden": positive and bits["hidden"],
        "direct_conflict": positive and bits["raw_conflict"],
        "any_explicit_gap": strong and bits["gap"],
        "tested": numeric is not None,
        "numeric_conflict": bool(numeric and numeric["minimum"]),
        "needs_check": positive and bits["gap"] and numeric is None,
    }


def summarize(data):
    early = gap.archive()
    preceding = historical()
    need(
        data["subset"].keys()
        == {
            name
            for name, row in data["pilot"].items()
            if row["A"][0] == row["B"][0] == "D"
        }
    )
    reports = {}
    for panel, table in (
        ("formal", gap.trial.archive()),
        ("pilot", gap.a.transfer.archive()),
    ):
        rows = data[panel]
        need(rows.keys() == table.keys())
        totals, pairs = Counter(), Counter()
        by_case = {}
        for name, case in table.items():
            row = rows[name]
            need(row["minimum"] == max(case["states"][-1][1:]))
            obs = early[name]["observations"]
            need(row["turn"] >= obs[-1][0])
            if not early[name]["gap"]:
                need(row["turn"] == obs[-1][0])
            if panel == "formal":
                past = preceding[name]
                need(
                    int(past["turn"]) == row["turn"]
                    and int(past["current_minimum"]) == row["minimum"]
                )
                grades = past["reader_a"] + past["reader_b"]
                numeric = row["claim"]
                need((numeric is not None) == (grades == "DD"))
            else:
                grades = row["A"][0] + row["B"][0]
                numeric = data["subset"][name]["claim"] if grades == "DD" else None
            counts = classify(compare(early[name], case), grades, numeric)
            counts["lost_claim_conflict"] = False
            if counts["numeric_conflict"]:
                audit = data["subset"][name]
                need(grades == "DD" and 27 in row["A"][1] and 27 in row["B"][1])
                at, last = audit["timeline"][-1]
                need(
                    at <= row["turn"]
                    and last["raw"][0] == numeric["selected"]
                    and max(last["raw"][3:]) == numeric["minimum"]
                )
                counts["lost_claim_conflict"] = max(last["preview"][3:]) == 0
            totals.update({k: int(v) for k, v in counts.items()})
            pairs[grades] += 1
            by_case[name] = {"grades": grades, **counts}
        reports[panel] = {
            "n": len(rows),
            "summary": dict(totals),
            "pairs": dict(pairs),
            "cases": by_case,
        }
    return reports


if __name__ == "__main__":
    data = h.get(DOC)
    need(h.digest(data) == DIGEST)
    print(
        h.encode(
            {
                k: {f: v for f, v in r.items() if f != "cases"}
                for k, r in summarize(data).items()
            }
        )
    )
