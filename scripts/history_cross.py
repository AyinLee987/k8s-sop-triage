"""R203. Regrade copies of HolmesGPT reports without changing original labels."""

import re
from random import Random

from scripts import history_edits as edit
from scripts import history_live as live
from scripts import history_transfer as task
from scripts import history_transfer_score as old
from scripts import secondary_audit

h, require, ROOT = task.h, task.require, old.ROOT
SEED = 2026123203
ARMS = ("O", "B", "E", "I")
FORMAL = old.BATCHES["v4-learn-S0"]


def alerts(ledger, eligible):
    """Resolve list citations from two sealed R196 reads. Ignore retrospective tags."""
    jobs = task.design()
    require(ledger.keys() == jobs.keys())
    out = {}
    for k, (slot, _, rep) in jobs.items():
        record = ledger[k]
        require(not record["issue"])
        ids = set()
        for part, i, loc, _ in record["alerts"]:
            if part != "list" or loc is None or i not in eligible[slot]:
                continue
            require(
                type(i) is int
                and len(loc) == 3
                and all(type(t) is int and t >= 0 for t in loc)
                and 8 <= loc[2] - loc[1] <= 220
            )
            ids.add(i)
        out[slot, rep] = ids
    return out


def routes():
    ref = old.reference()
    eligible = {s: sorted(i for k, i in ref if k == s) for s in task.roster()}
    cues = alerts(h.get(ROOT / "HOLMES_TRANSFER.json"), eligible)
    result = {}
    for s, ids in eligible.items():
        first = cues.get((s, 1), set())
        both = first & cues.get((s, 2), set())
        result[s] = {
            "O": [],
            "B": [i for i in ids if ref[s, i][2]],
            "E": sorted(first),
            "I": sorted(both),
        }
    return result


def plan(actions):
    rng = Random(SEED)
    jobs = []
    for rep in (1, 2):
        group = [
            [s, list(move), rep]
            for s, arms in sorted(actions.items())
            for move in sorted({tuple(z) for z in arms.values()})
        ]
        rng.shuffle(group)
        jobs.extend(group)
    require(len(jobs) <= 160)
    return live.numbered(jobs)


def paper_text(paper, move):
    if not move:
        return paper["answer"]
    text = edit.materialize(paper, move)
    obj, state = task.io.diagnosis_block(text)
    require(state == "complete" and text.count(edit.NOTE) == 1)
    kept = []
    for i, item in enumerate(paper["list"], 1):
        if i in move:
            note = f"原清单第 {i} 项原始记录（已撤回归类） " + h.encode(
                {k: v for k, v in item.items() if k != "role"}
            )
            require(text.count(note) == 1 and item["role"] == "secondary")
        else:
            kept.append(item)
    require(kept and obj["root_causes"] == kept)
    return text


def preflight(papers, actions):
    """Keep the whole original when a copy would lose its last cause or JSON fence."""
    effective = {}
    skipped = {}
    for s, arms in actions.items():
        effective[s] = {}
        paper = papers[s]
        for a, move in arms.items():
            effective[s][a] = move
            if not move:
                continue
            text = paper["answer"].strip()
            obj, status = task.io.diagnosis_block(text)
            reason = None
            if status != "complete" or edit.json_fence(text) is None:
                reason = "format"
            else:
                require(obj["root_causes"] == paper["list"])
                edit.inspect(edit.secondaries(paper), {"move": move})
                span = edit.json_fence(text)
                marker = text.rfind("```", 0, span.body_start)
                if (
                    marker <= 0
                    or text[marker : span.body_start].strip().lower() != "```json"
                ):
                    reason = "format"
                elif len(move) == len(paper["list"]):
                    reason = "empty"
            if reason:
                skipped[s, a] = reason
                effective[s][a] = []
    return effective, skipped


def prepare(prior, lab=task.archive_check.ROOT):
    """Bind reports and public cues to private receipts. Fail closed on mismatch."""
    edit.audit.verify(lab, prior, 196)
    papers = task.archive(lab)
    ref = old.reference()
    actions = routes()
    for batch, cases in old.BATCHES.items():
        for s in task.roster():
            if not s.startswith(cases):
                continue
            raw = task.io.read_response(lab / batch / (s + ".json"))["result"]
            h.safe(raw)
            if s in task.EXCLUDED:
                require(not any(actions[s].values()))
                papers[s] = {"answer": raw}
                continue
            p = papers[s]
            obj, state = task.io.diagnosis_block(raw)
            require(state == "complete" and obj["root_causes"] == p["list"])
            p["answer"] = raw
            ids = edit.secondaries(p)
            require(ids == sorted(i for k, i in ref if k == s))
            require(
                actions[s]["B"]
                == [
                    i for i in ids if secondary_audit.rule(p["list"][i - 1]["explains"])
                ]
            )
    require(papers.keys() == actions.keys())
    actions, skipped = preflight(papers, actions)
    # Frozen batch. Incompatible originals were already excluded from editing.
    require(not skipped)
    jobs = plan(actions)
    prompts = {}
    for k, (s, move, _) in jobs.items():
        answer = paper_text(papers[s], move)
        text = live.grade.prompt(s[:4], answer)
        require(
            not re.search(
                r"\bF[TLV]\d{2}\b|HolmesGPT|deepseek|results[/\\]holmes_batch|[A-Z]:\\Users\\",
                text,
                re.IGNORECASE,
            )
        )
        prompts[k] = text

    def inspect(k, result):
        return live.grade.inspect(jobs[k][0][:4], result)

    return live.Stage(h.EDITOR, live.grade.SHAPE, jobs, prompts, inspect)
