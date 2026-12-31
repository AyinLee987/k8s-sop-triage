"""R344. Freeze the interim list and its length-matched control before the final reads."""

from scripts import history_regrade as source
from scripts import relay_score as score
from scripts import relay_sessions as s
from scripts import rpc_result as cost

h, need = s.h, s.need
DOC = s.DOC.with_name("RELAY_REGISTERED.json")
DIGEST = "12bb1eb154e73ce8fa82aa1fdf99f4aa2c161dd6ff267d29d528854e26274e66"


def labels(keys):
    truth = {}
    for k in keys:
        target = [item["object"]["name"] for item in source._truth(k.split("-")[0])]
        need(
            target
            and set(target) <= set(s.inp.NAMES)
            and len(target) == len(set(target))
        )
        truth[k] = target
    return truth


def match(initial, sham, meta):
    answered = {k for k, v in initial.items() if v}
    return {
        "filled": len(answered),
        "slots": sum(len(initial[k]) for k in answered),
        "backfill": sorted(
            k for k in answered if len(meta[k]["seen"]) < len(initial[k])
        ),
        "matching": sorted(k for k in answered if initial[k] == sham[k]),
        "overlap": sorted(
            [k, name] for k in answered for name in set(initial[k]) & set(sham[k])
        ),
        "unseen": sorted(
            [k, name]
            for k in answered
            for name in set(initial[k]) - set(meta[k]["seen"])
        ),
    }


def grade(block, plan, seal):
    initial = s.intake(block, plan)
    _, sham = s.assignments(plan, initial)
    refs = labels(initial)
    early = score.early(initial, refs)
    need(early["advance"] == bool(seal))
    if seal:
        need(
            seal["model"] == h.EXECUTOR
            and seal["effort"] == "high"
            and seal["shape"] == plan["seal"]["shape"]
        )
    return {
        "plan": s.DIGEST,
        "first": block,
        "truth": refs,
        "initial": initial,
        "sham": sham,
        "balance": match(initial, sham, plan["pages"]),
        "usage": cost.cost(block),
        "early": early,
        "seal": seal,
    }


def build(root):
    plan, t, papers = s.start()
    need(h.encode(plan) == h.encode(s.verified()))
    block = s.execute(root, t, "first", False)
    initial = s.intake(block, plan)
    notes, _ = s.assignments(plan, initial)
    next_task = None
    if score.early(initial, labels(initial))["advance"]:
        next_task = s.task(papers, plan["pages"], plan["last"], "full", notes)
    return grade(block, plan, next_task.seal() if next_task else None), next_task


def verified():
    doc = h.get(DOC)
    need(h.digest(doc) == DIGEST)
    expected = grade(doc["first"], s.verified(), doc["seal"])
    need(h.encode(doc) == h.encode(expected))
    return doc


def last(root, *, run=False):
    doc, t = build(root)
    need(
        h.encode(doc) == h.encode(verified())
        and t is not None
        and doc["early"]["advance"]
    )
    if run:
        for j, r in doc["first"]["part"]["records"].items():
            if r["issue"]:
                need(not s.run.engine.exhausted(root / s.FOLDER / "first" / j))
    return s.execute(root, t, "last", run)


if __name__ == "__main__":
    doc = verified()
    for k in ["usage", "balance", "early"]:
        print(k, doc[k])
