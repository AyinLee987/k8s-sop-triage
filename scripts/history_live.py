"""R201. Read only fresh FV01 and FV08 receipts. Preserve the original score protocol."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from random import Random

from scripts import history_edits as edit
from scripts import history_regrade as grade
from scripts import history_specific as review
from scripts import secondary_review as old
from triage.holmes_io import diagnosis_block

SEED = 2026123201
h, require = edit.h, edit.require
CASES = ("FV01", "FV08")
MODELS = (h.EXECUTOR, h.EDITOR)


def numbered(items):
    return {f"{i:03}": row for i, row in enumerate(items, 1)}


def identities():
    items = [[c, m] for c in CASES for m in MODELS]
    Random(SEED).shuffle(items)
    return numbered(items)


def intake(lab):
    """Bind both workers to their original ticket and read back only public answers."""
    result = {}
    roster = h.get(lab / "roster.json")
    require([r["case"] for r in roster] == list(CASES))
    order = {tuple(v): s for s, v in identities().items()}
    for row in roster:
        case = row["case"]
        scene = lab / row["slot"]
        require((scene / "status").read_text().strip().endswith(" recovered"))
        require(set(row["seats"]) == set(MODELS))
        ticket = old.read_ticket(scene)
        for model, seat in row["seats"].items():
            s = order[case, model]
            d = lab / "seats" / seat
            old.verify_bytes(ticket.encode(), d / "ticket.sha")
            record = h.get(d / "cli.json")
            require(record["model"] == model and record["effort"] == "high")
            require(not any(x[1] == "completed" or x[2] == 0 for x in record["other"]))
            if not record["submitted"]:
                require(record["timeout"] and not (d / "end").exists())
                result[s] = {"state": "timeout"}
                continue
            raw = (d / "answer.md").read_bytes()
            old.verify_bytes(raw, d / "receipt")
            require(
                0
                <= float((d / "end").read_text()) - float((d / "opened").read_text())
                <= 720
            )
            text = raw.decode("utf-8-sig")
            h.safe(ticket + text)
            require(
                not old.BLIND.search(ticket + text)
                and not any(x in ticket + text for x in (case, model, seat))
            )
            obj, state = diagnosis_block(text)
            if state != "complete" or type(obj.get("root_causes")) is not list:
                result[s] = {"state": "unstructured", "answer": text}
                continue
            roots = obj["root_causes"]
            require(
                all(
                    type(item) is dict and item.get("role") in ("primary", "secondary")
                    for item in roots
                )
            )
            result[s] = {
                "state": "complete",
                "ticket": ticket,
                "answer": text,
                "body": review.first.screen.strip_decision(text),
                "list": roots,
            }
    require(result.keys() == identities().keys())
    return result


@dataclass
class Stage:
    model: str
    schema: dict
    jobs: dict
    prompts: dict
    decode: object

    def seal(self):
        require(self.jobs.keys() == self.prompts.keys())
        return {
            "sign": h.digest([self.jobs, self.prompts]),
            "shape": h.digest(self.schema),
            "model": self.model,
            "effort": "high",
        }


def initial(papers):
    keys = sorted(s for s, p in papers.items() if p["state"] == "complete")
    Random(SEED).shuffle(keys)
    jobs = numbered([[s, "open", 1] for s in keys])
    inputs = {k: review.prompt(papers[s], "open") for k, (s, _, _) in jobs.items()}

    def parse(k, result):
        s = jobs[k][0]
        return review.inspect(papers[s], "open", result)

    return Stage(h.EDITOR, review.SHAPE, jobs, inputs, parse)


def read_cues(papers, stage, runs, receipts):
    """Supply only exact text received, never retrospective issue names or outcomes."""
    cues = {k: [] for k in papers}
    require(stage.jobs.keys() == receipts.keys())
    for k, (s, _, _) in stage.jobs.items():
        if receipts[k]["issue"]:
            continue
        d = runs / k
        raw = (d / "events.jsonl").read_bytes()
        require(hashlib.sha256(raw).hexdigest() == receipts[k]["sha"])
        result = h.decode(raw, d, False)["result"]
        marks = stage.decode(k, result)
        require(marks == receipts[k]["marks"])
        for a, (part, i, loc) in zip(result["alerts"], marks, strict=True):
            if loc is not None and (part == "body" or i in edit.secondaries(papers[s])):
                cues[s].append({f: a[f] for f in ("section", "index", "quote", "why")})
    return cues


def next_jobs(eligible, cues):
    jobs = []
    require(eligible.keys() == cues.keys())
    for s, ids in sorted(eligible.items()):
        if not ids:
            continue
        jobs.append([s, "A", 1])
        arm = edit.canonical("D", cues[s])
        if arm != "A":
            jobs.append([s, arm, 1])
    Random(SEED).shuffle(jobs)
    return numbered(jobs)


def editing(papers, cues):
    eligible = {
        s: edit.secondaries(p) if p["state"] == "complete" else []
        for s, p in papers.items()
    }
    jobs = next_jobs(eligible, cues)
    inputs = {k: edit.prompt(papers[s], cues[s], a) for k, (s, a, _) in jobs.items()}

    def parse(k, result):
        return edit.inspect(eligible[jobs[k][0]], result)

    return Stage(h.EXECUTOR, edit.SHAPE, jobs, inputs, parse)


def decisions(eligible, cues, actions):
    jobs = next_jobs(eligible, cues)
    require(jobs.keys() == actions.keys())
    edits = {
        (s, a): edit.inspect(eligible[s], {"move": actions[k]})
        for k, (s, a, _) in jobs.items()
    }
    out = {}
    for s, ids in sorted(eligible.items()):
        arm = edit.canonical("D", cues[s])
        e = edit.numbers(cues[s])
        require(set(e) <= set(ids))
        out[s] = {
            "O": [],
            "A": edits[s, "A"] if ids else [],
            "D": edits[s, arm] if ids else [],
            "E": e,
        }
    return out


def grade_jobs(routes):
    rng = Random(SEED)
    jobs = []
    for r in (1, 2):
        current = [
            [s, list(move), r]
            for s, x in sorted(routes.items())
            for move in sorted({tuple(m) for m in x.values()})
        ]
        rng.shuffle(current)
        jobs.extend(current)
    return numbered(jobs)


def grading(papers, routes):
    names = identities()
    jobs = grade_jobs(
        {s: v for s, v in routes.items() if papers[s]["state"] != "timeout"}
    )
    prompts = {}
    for k, (s, move, _) in jobs.items():
        p = papers[s]
        if p["state"] == "unstructured":
            require(not move)
            answer = p["answer"]
        else:
            answer = edit.materialize(p, move)
        prompts[k] = grade.prompt(names[s][0], answer)

    def parse(k, result):
        return grade.inspect(names[jobs[k][0]][0], result)

    return Stage(h.EDITOR, grade.SHAPE, jobs, prompts, parse)
