"""Validation-only replay of three frozen review prompts from the FL pilot."""

from __future__ import annotations

import random
from pathlib import Path

from scripts import secondary_review as pilot
from scripts.harness_audit import verify_session
from scripts.harness_probe import cost
from scripts.harness_session import call, digest, get, safe
from scripts.harness_transfer import pairwise
from scripts.p0_step_trial import seal
from triage.trajectory import diagnosis_block

STUDY = tuple(f"FV{i:02d}" for i in range(1, 9))
PATCH = {"base": "", "scope": pilot.SCOPE, "path": pilot.SCOPE + pilot.PATH}
SEED = 2026122810


def inputs(lab):
    papers = {}
    for r in get(lab / "roster.json"):
        case = r["case"]
        if case not in STUDY:
            continue
        ticket = pilot.read_ticket(lab / r["slot"])
        if set(r["seats"]) != set(pilot.AUTHORS):
            raise ValueError("incomplete seats")
        for model, key in r["seats"].items():
            folder = lab / "seats" / key
            pilot.verify_bytes(ticket.encode(), folder / "ticket.sha")
            raw = (folder / "answer.md").read_bytes()
            pilot.verify_bytes(raw, folder / "receipt")
            answer = pilot.BLIND.sub(
                "[匿名]", raw.decode("utf-8-sig").replace(key, "[匿名]")
            )
            safe(ticket + answer)
            report, status = diagnosis_block(answer)
            identity = case, pilot.AUTHORS[model]
            if status != "complete" or identity in papers:
                raise ValueError("malformed or duplicate answer")
            slots = {
                str(i): obj
                for i, obj in enumerate(report["root_causes"], 1)
                if obj["role"] == "secondary"
            }
            papers[identity] = {"ticket": ticket, "report": answer, "secondary": slots}
    if set(papers) != {(c, a) for c in STUDY for a in pilot.AUTHORS.values()}:
        raise ValueError("missing archived answer")
    return papers


def plan(papers):
    active = [list(k) for k, v in sorted(papers.items()) if v["secondary"]]
    rng = random.Random(SEED)
    jobs = []
    for rep in (1, 2):
        block = [[c, who, a, rep] for c, who in active for a in PATCH]
        rng.shuffle(block)
        jobs.extend(block)
    prompts = [digest(pilot.packet(papers[c, who], PATCH[a])) for c, who, a, _ in jobs]
    return {
        "cohort": [
            [c, w, digest(papers[c, w]), list(papers[c, w]["secondary"])]
            for c, w in sorted(papers)
        ],
        "jobs": jobs,
        "requests": prompts,
    }


def extract(paper, result):
    if not isinstance(result, dict) or not result.keys() <= paper["secondary"].keys():
        raise ValueError("unexpected action")
    moves = {}
    for n in paper["secondary"]:
        item = result.get(n)
        try:
            good = isinstance(item, dict) and pilot.valid_item(item, paper)
        except (KeyError, AttributeError, TypeError):
            good = False
        moves[n] = item["move"] if good else None
    return moves


def execute(lab, root, *, audit=True):
    if not audit:
        if root.resolve().is_relative_to(Path(__file__).resolve().parents[1]):
            raise ValueError("private directory required")
        root.mkdir(parents=True, exist_ok=True)
    papers = inputs(lab)
    frozen = seal(root / "design.json", plan(papers), audit)
    use = verify_session if audit else call

    def one(slot):
        c, who, a, rep = frozen["jobs"][slot]
        paper = papers[c, who]
        prompt, shape = pilot.packet(paper, PATCH[a])
        session = use(root / f"job-{slot:03d}", prompt, shape, fixed_read=True)
        return {
            "case": c,
            "author": who,
            "arm": a,
            "rep": rep,
            "moves": extract(paper, session["result"]),
            **cost(session),
        }

    n = len(frozen["jobs"]) // 2
    observed = []
    for i in (0, 1):
        block = pairwise(one, range(i * n, (i + 1) * n))
        observed.extend(seal(root / f"block-{i + 1}.json", block, audit))
    return papers, seal(root / "actions.json", observed, audit)
