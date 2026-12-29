"""Validate R200 session inputs and public marks against a private, read-only archive."""

import argparse
import hashlib
from pathlib import Path

from scripts import history_edits as edits
from scripts import history_regrade as grade
from scripts import history_revision_score as score
from scripts import history_variants as variants

h, require = edits.h, edits.require
EDIT = "0f8ea4ccf6674ef0ccc44800f53219829dae9e53828802ad2ea46b763c2f4800"
GRADE = "4f40e8802e4ac9e4392ee3e8d987c2b18f48cc65846f00331e870cac5516b66a"


def session(d, model, shape, prompt, inspect):
    require(
        h.get(d / "input.json") == {"prompt": prompt, "model": model, "effort": "high"}
    )
    require(h.get(d / "schema.json") == shape)
    log = h.get(d / "exit.json")
    require(log["args"] == h.digest(h.arguments(d, model, False)))
    raw = (d / "events.jsonl").read_bytes()
    data = {
        "sha": hashlib.sha256(raw).hexdigest(),
        "status": log["status"],
        "time": log["elapsed"],
        "issue": "exit",
        "usage": None,
        "marks": None,
    }
    if log["status"] != 0:
        return data
    try:
        data["issue"] = "events"
        decoded = h.decode(raw, d, False)
        u = decoded["usage"]
        data["usage"] = [
            u["input_tokens"],
            u["output_tokens"],
            u.get("cached_input_tokens", 0),
        ]
        data["issue"] = "content"
        data["marks"] = inspect(decoded["result"])
        data["issue"] = ""
    except (ValueError, TypeError, KeyError, AttributeError):
        pass
    return data


def check(d, model, shape, jobs, inputs, lock, parse):
    require(h.digest([jobs, inputs]) == lock)
    require(
        h.get(d / "freeze.json")
        == {"sign": lock, "shape": h.digest(shape), "model": model, "effort": "high"}
    )
    summary = h.get(d / "summary.json")
    require(jobs.keys() == inputs.keys() == summary.keys())
    for k, (s, _, _) in jobs.items():
        item = session(d / k, model, shape, inputs[k], lambda x, slot=s: parse(slot, x))
        require(item == summary[k])
    return {
        k: {f: x[f] for f in ("marks", "issue", "usage")} for k, x in summary.items()
    }


def recover(lab, runs):
    lab = lab.resolve()
    runs = runs.resolve()
    papers, cues = edits.archive(lab, runs / "specific192")
    eligible = {s: edits.secondaries(p) for s, p in papers.items()}
    jobs = edits.design(eligible, cues)
    inputs = {k: edits.prompt(papers[s], cues[s], a) for k, (s, a, _) in jobs.items()}
    edit = check(
        runs / "edits200",
        h.EXECUTOR,
        edits.SHAPE,
        jobs,
        inputs,
        EDIT,
        lambda s, x: edits.inspect(eligible[s], x),
    )
    actions = {k: x["marks"] or [] for k, x in edit.items()}
    routes = variants.plan(eligible, cues, actions)
    cases = variants.grading_lanes(lab)
    jobs, inputs = variants.generate(papers, routes, cases)
    read = check(
        runs / "grades200",
        h.EDITOR,
        grade.SHAPE,
        jobs,
        inputs,
        GRADE,
        lambda s, x: grade.inspect(cases[s], x),
    )
    return {"edit": edit, "grade": read}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--lab", type=Path, required=True)
    p.add_argument("--runs", type=Path, required=True)
    args = p.parse_args()
    data = recover(args.lab, args.runs)
    require(data == h.get(score.ROOT / "HISTORY_REVISIONS.json"))
    print(h.encode(score.summarize(data)["cost"]))


if __name__ == "__main__":
    main()
