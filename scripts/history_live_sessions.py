"""R201. Grade fresh reports only after both scenes close, without cluster access."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from scripts import history_live as t
from scripts import history_revision_audit as audit
from scripts import majority_session as cli

h, require = t.h, t.require


def lock(path, data, run):
    if run and not path.exists():
        h.put(path, data)
    require(h.get(path) == data)


def execute(stage, folder, run=False):
    folder = folder.resolve()
    if run:
        folder.mkdir(exist_ok=True)
    lock(folder / "freeze.json", stage.seal(), run)

    def receive(k):
        d = folder / k
        prompt = stage.prompts[k]
        h.safe(prompt)
        if run and not d.exists():
            inputs = {
                "schema": stage.schema,
                "input": {"prompt": prompt, "model": stage.model, "effort": "high"},
            }
            cli._run(d, inputs, h.arguments(d, stage.model, False))
        return audit.session(
            d, stage.model, stage.schema, prompt, lambda result: stage.decode(k, result)
        )

    keys = list(stage.jobs)
    summary = {}
    for i in range(0, len(keys), 3):
        batch = keys[i : i + 3]
        with ThreadPoolExecutor(max_workers=3) as pool:
            summary.update(zip(batch, pool.map(receive, batch), strict=True))
    lock(folder / "summary.json", summary, run)
    return summary


def project(rows):
    return {k: {f: v[f] for f in ("issue", "usage", "marks")} for k, v in rows.items()}


def run_all(lab, folder, run=False):
    papers = t.intake(lab)
    if run:
        folder.mkdir(exist_ok=True)
    state = {
        s: {
            "state": p["state"],
            "eligible": t.edit.secondaries(p) if p["state"] == "complete" else [],
        }
        for s, p in sorted(papers.items())
    }
    lock(folder / "inputs.json", h.digest(papers), run)
    first = t.initial(papers)
    marks = execute(first, folder / "review", run)
    cues = t.read_cues(papers, first, folder / "review", marks)
    second = t.editing(papers, cues)
    moves = execute(second, folder / "editor", run)
    routes = t.decisions(
        {s: x["eligible"] for s, x in state.items()},
        cues,
        {k: v["marks"] or [] for k, v in moves.items()},
    )
    third = t.grading(papers, routes)
    require(len(papers) + len(marks) + len(moves) + len(third.jobs) <= 48)
    grades = execute(third, folder / "grade", run)
    return {
        "papers": state,
        "review": project(marks),
        "editor": project(moves),
        "grade": project(grades),
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--lab", type=Path, required=True)
    p.add_argument("--runs", type=Path, required=True)
    p.add_argument(
        "--run", action="store_true", help="start new Codex sessions for missing jobs"
    )
    args = p.parse_args()
    folder = args.runs.resolve()
    results = run_all(args.lab.resolve(), folder, args.run)
    lock(folder / "outputs.json", results, args.run)
    print(h.encode({k: len(v) for k, v in results.items()}))


if __name__ == "__main__":
    main()
