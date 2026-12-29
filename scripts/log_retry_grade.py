"""R233. Two independent blind V4 readings of each submitted, valid Sol answer.

Use history_live_sessions.execute(prepare(lab), folder, run=True) for a new
private batch. audit() replays receipts only. The secondary read is never an
additional diagnostic trial.
"""

import argparse
from pathlib import Path
from random import Random

from scripts import history_live as live
from scripts import history_live_sessions as sessions
from scripts import history_revision_score as prior
from triage.holmes_io import diagnosis_block

h, require = live.h, live.require
SEED = 2026123233
CASES = ("FV08", "FL06")
ARMS = ("A", "B", "C")


def identities(cases=CASES, seed=SEED):
    require(len(cases) == 2 and len(set(cases)) == 2)
    names = [[case, arm] for case in cases for arm in ARMS]
    Random(seed).shuffle(names)
    return live.numbered(names)


def read_seat(folder, ticket, case):
    live.old.verify_bytes(ticket.encode("utf8"), folder / "ticket.sha")
    cli = h.get(folder / "cli.json")
    require(cli["model"] == h.EXECUTOR and cli["effort"] == "high")
    require(not any(x[1] == "completed" or x[2] == 0 for x in cli["other"]))
    require(type(cli["submitted"]) is type(cli["timeout"]) is bool)
    end = folder / "end"
    if not cli["submitted"]:
        require(not end.exists())
        return ("timeout" if cli["timeout"] else "invalid"), None

    elapsed = float(end.read_text()) - float((folder / "opened").read_text())
    require(0 <= elapsed <= 720)
    raw = (folder / "answer.md").read_bytes()
    live.old.verify_bytes(raw, folder / "receipt")
    answer = raw.decode("utf-8-sig")
    h.safe(answer)
    require(case not in answer and folder.name not in answer)
    obj, state = diagnosis_block(answer)
    roots = obj.get("root_causes") if state == "complete" else None
    if type(roots) is not list or any(
        type(row) is not dict or row.get("role") not in ("primary", "secondary")
        for row in roots
    ):
        return "invalid", None
    return "complete", answer


def confirmed_restore(lab, scene, case, cases, seed):
    if (scene / "status").read_text(encoding="utf8").strip().endswith(" recovered"):
        return
    # R250 retained a failed source check *after* both restore checks passed.
    # Accept only that sealed scene, with the source restart independently verified.
    from scripts import handoff_live as handoff

    require({"cases": cases, "seed": seed} == handoff.CHECKS and case == "FV08")
    first = handoff.seal(lab)[0]
    require(first["case"] == case and scene == lab / first["slot"])
    require(handoff.restart.verify(lab, scene)["postcheck"] == "source_changed")


def intake(lab, *, cases=CASES, seed=SEED):
    roster = h.get(lab / "roster.json")
    require([r["case"] for r in roster] == list(cases))
    require(len({r["slot"] for r in roster}) == len(cases))
    names = identities(cases, seed)
    seen = set()
    states, answers = {}, {}
    for row in roster:
        case, seats = row["case"], row["seats"]
        require(row["cluster"] == 2 and set(seats) == set(ARMS))
        require(row["slot"].isalnum())
        scene = lab / row["slot"]
        confirmed_restore(lab, scene, case, cases, seed)
        ticket = live.old.read_ticket(scene)
        h.safe(ticket)
        for s, (target, arm) in names.items():
            if target != case:
                continue
            seat = seats[arm]
            require(seat.isalnum() and seat not in seen)
            seen.add(seat)
            states[s], answer = read_seat(lab / "seats" / seat, ticket, case)
            if answer is not None:
                answers[s] = answer
    require(states.keys() == names.keys())
    return states, answers


def jobs(states, *, cases=CASES, seed=SEED):
    require(states.keys() == identities(cases, seed).keys())
    require(all(v in ("complete", "timeout", "invalid") for v in states.values()))
    valid = sorted(k for k, v in states.items() if v == "complete")
    rng = Random(seed)
    schedule = []
    for rep in (1, 2):
        order = valid.copy()
        rng.shuffle(order)
        schedule.extend([s, rep] for s in order)
    return live.numbered(schedule)


def _stage(states, answers, *, cases=CASES, seed=SEED):
    names = identities(cases, seed)
    schedule = jobs(states, cases=cases, seed=seed)
    prompts = {
        k: live.grade.prompt(names[s][0], answers[s]) for k, (s, _) in schedule.items()
    }

    def decode(k, result):
        return live.grade.inspect(names[schedule[k][0]][0], result)

    return live.Stage(h.EDITOR, live.grade.SHAPE, schedule, prompts, decode)


def prepare(lab: Path, *, cases=CASES, seed=SEED) -> live.Stage:
    """Blind single-report prompts. Neither worker identity nor tool receipts are added."""
    return _stage(*intake(lab, cases=cases, seed=seed), cases=cases, seed=seed)


def audit(lab: Path, folder: Path, *, cases=CASES, seed=SEED):
    """Recreate both passes from private files and return only the scored labels."""
    states, answers = intake(lab, cases=cases, seed=seed)
    stage = _stage(states, answers, cases=cases, seed=seed)
    require({d.name for d in folder.iterdir() if d.is_dir()} == stage.jobs.keys())
    records = sessions.execute(stage, folder, run=False)
    data = {
        "papers": states,
        "grade": sessions.project(records),
        "grade_timeout": [k for k, x in records.items() if x["status"] == "timeout"],
        "grade_ms": sum(round(x["time"] * 1000) for x in records.values()),
    }
    summarize(data, cases=cases, seed=seed)
    return data


def summarize(data, *, cases=CASES, seed=SEED):
    """Keep all six workers in each denominator. Unscored causes remain unknown."""
    states, grades = data["papers"], data["grade"]
    names = identities(cases, seed)
    schedule = jobs(states, cases=cases, seed=seed)
    require(grades.keys() == schedule.keys())
    usage = prior.cost(grades)
    timeouts = data["grade_timeout"]
    require(type(timeouts) is list and timeouts == sorted(set(timeouts)))
    require(all(k in grades and grades[k]["issue"] == "exit" for k in timeouts))
    require(type(data["grade_ms"]) is int and data["grade_ms"] >= 0)
    usage.update(ms=data["grade_ms"], timeout=len(timeouts))
    index = {tuple(job): k for k, job in schedule.items()}
    reads = []
    for rep in (1, 2):
        results = {arm: {} for arm in ARMS}
        for s, (case, arm) in names.items():
            state = states[s]
            marks = None
            if state == "complete":
                k = index[s, rep]
                marks = prior.judge(case, grades[k]["marks"])
                if marks is None:
                    state = "grade_timeout" if k in timeouts else "grade_invalid"
            results[arm][case] = {
                "state": state,
                "success": bool(marks and marks["success"]),
                "strict": bool(marks and marks["strict"]),
                "extra": marks["extra"] if marks else None,
                "causes": marks["causes"] if marks else None,
            }
        totals = {}
        for arm, rows in results.items():
            scored = [v for v in rows.values() if v["state"] == "complete"]
            totals[arm] = {
                "n": len(rows),
                "graded": len(scored),
                "success": sum(v["success"] for v in scored),
                "strict": sum(v["strict"] for v in scored),
                "extra": sum(v["extra"] for v in scored),
                "missed": sum(
                    position != "对" for v in scored for position, _ in v["causes"]
                ),
            }
        reads.append({"cases": results, "totals": totals})
    return {
        "cost": usage,
        "timeout": [names[s] for s in names if states[s] == "timeout"],
        "invalid": [names[s] for s in names if states[s] == "invalid"],
        "reads": reads,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lab", type=Path, required=True)
    parser.add_argument("--runs", type=Path, required=True)
    args = parser.parse_args()
    print(h.encode(summarize(audit(args.lab, args.runs))))
