"""R286. Rerun a review from every possible candidate first decision, including none."""

from __future__ import annotations

from random import Random

from scripts import symptom_self_review as s

h, need = s.h, s.need
SEED = 2026123286
SIGN = "757de5d65ff3af4d4b568f0c3b08ccb346b589a7f65e99bacce7794f69765183"
ARMS = {"blind": None, "keep": (), "two": (2,), "three": (3,), "both": (2, 3)}
INSTRUCTION = """这次需要逐项给出独立决定。若提供了一份初审方案，只列建议转附记的原序号，未列的次因建议保留。初审可能正确或错误，按证据核对。有初审方案时，各项 revision 填 same 表示维持该条的初审动作，或 change 表示你发现该条不合适并决定改动。初审方案未提供时每项均填 hidden。move 始终填本次是否转附记。"""
PREFIX = "\n初审方案转附记序号："


def options(ix):
    need(ix in ([2], [2, 3]))
    return [k for k, v in ARMS.items() if v is None or set(v) <= set(ix)]


def design(indices):
    rng = Random(SEED)
    tasks = []
    for r in (1, 2):
        keys = sorted(indices)
        rng.shuffle(keys)
        for name in keys:
            arms = options(indices[name])
            rng.shuffle(arms)
            tasks.extend([name, a, r] for a in arms)
    return s.r.t.numbered(tasks)


def view(paper, arm):
    need(arm in options(s.r.t.edit.secondaries(paper)))
    return {**paper, "previous": list(ARMS[arm] or ())}


def prompt(paper, arm):
    content = s.r.packet(view(paper, arm), "C")
    need(PREFIX not in content)
    action = ARMS[arm]
    prior = h.encode(list(action)) if action is not None else "未提供"
    msg = content + "\n" + INSTRUCTION + PREFIX + prior
    h.safe(msg)
    return msg


def inspect(paper, arm, x):
    p = view(paper, arm)
    y = s.evaluate(p, "I" if arm == "blind" else "S", x)
    s.number.review.revised(p, y["move"])
    return y


def setup(papers):
    indices = {k: s.r.t.edit.secondaries(v) for k, v in papers.items()}
    jobs = design(indices)
    need(len(indices) == 33 and len(jobs) == 238)
    prompts = {j: prompt(papers[k], arm) for j, (k, arm, _) in jobs.items()}
    need(len(set(prompts.values())) == 119)
    for k, p in papers.items():
        base = s.r.packet(p, "C") + "\n" + INSTRUCTION
        need(
            all(
                prompts[j].split(PREFIX)[0] == base
                for j, (key, _, _) in jobs.items()
                if key == k
            )
        )
    shapes = dict.fromkeys(ARMS, s.SHAPE)
    sign = h.digest([jobs, prompts, shapes, h.EXECUTOR, "high"])
    return jobs, prompts, shapes, sign


def prepare(root):
    papers = s.sources(root)
    need(s.setup(papers)[-1] == s.SIGN)
    return papers, setup(papers)


def execute(root, *, run=False):
    papers, batch = prepare(root)
    return s.r.batch_reviews(
        papers, batch, root / "forks286a", SIGN, inspect, 192, run=run
    )
