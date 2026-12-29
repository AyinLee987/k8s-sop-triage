"""R233. Report the two live triads by case, without treating repeat grades as new cases."""

import argparse
from pathlib import Path

from scripts import log_retry_receipts as r

h, need, grade = r.h, r.need, r.grade
DOC = Path(__file__).resolve().parents[1] / "docs" / "LOG_RETRY_LIVE.json"
DIGEST = "e75ef907830b82e1e1b356894cffb0599a6a0fb1a7bc836eec1f2964b82b1b6b"
CLOSED = {"recovered": 2, "original_unchanged": 15, "temporary_nodes": 0}


def recover(lab, runs):
    source = r.recover(lab)
    source["release"] = h.get(lab / "closed.json")
    source["judgment"] = grade.audit(lab, runs)
    return source


def changes(row):
    calls = row["calls"]
    summary = r.summarize(row)
    miss = summary["missing"]
    first = miss[0] if miss else None
    first_retry = next((step[2] for step in summary["repeat"]), None)
    after = [x["tool"] for x in calls[first:] if x["state"] == "ok"] if first else []
    times = []
    for _, last, now, _ in summary["repeat"]:
        older, newer = calls[last - 1], calls[now - 1]
        need(newer["pod"] == older["pod"] and last < now)
        # Rounded server time, not proof that the model or human saw this response.
        times.append(newer["at_ms"] - older["at_ms"] - older["duration_ms"])
    return {
        **summary,
        "initial": first,
        "first_repeat": first_retry,
        "ok_after": len(after) if first else None,
        "repeat_gaps_ms": times,
    }


def summarize(data):
    need(data["release"] == CLOSED and data["echo"] == dict.fromkeys(grade.ARMS, True))
    need(set(data["scenes"]) == set(grade.CASES))
    marks = grade.summarize(data["judgment"])
    out = {}
    for case, scene in data["scenes"].items():
        need(set(scene["workers"]) == set(grade.ARMS))
        need(scene["wait"] >= 600 and 0 <= scene["same"] <= scene["common"] <= 32)
        out[case] = {}
        for arm, row in scene["workers"].items():
            result = changes(row)
            grades = [z["cases"][arm][case] for z in marks["reads"]]
            if not row["submitted"]:
                need(
                    all(
                        not v["success"] and v["state"] in ("invalid", "timeout")
                        for v in grades
                    )
                )
            result["grades"] = [v["success"] for v in grades]
            result["strict"] = [v["strict"] for v in grades]
            result["extra"] = [v["extra"] for v in grades]
            out[case][arm] = result
    return {
        "cases": out,
        "per_read": [z["totals"] for z in marks["reads"]],
        "grading": marks["cost"],
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--lab", type=Path)
    p.add_argument("--runs", type=Path)
    args = p.parse_args()
    data = h.get(DOC)
    need(h.digest(data) == DIGEST)
    need(bool(args.lab) == bool(args.runs))
    if args.lab:
        need(recover(args.lab, args.runs) == data)
    print(h.encode(summarize(data)))
