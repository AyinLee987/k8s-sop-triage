"""R244. Does revealing the previous secondary edit improve a fresh pass by the same model?"""

from __future__ import annotations

from random import Random

from scripts import symptom_holmes_score as hm

h, need, r, number = hm.h, hm.need, hm.hm.r, hm.hm.number
SEED = 2026123244
SIGN = "02b5a050a55b9b0ec915339460e0d38832469e309718940e7d56022d70eb5b43"
FIELD = {"type": "string", "enum": ["hidden", "same", "change"]}
ITEM = h.schema(**r.ITEM["properties"], revision=FIELD)
SHAPE = h.schema(items={"type": "array", "items": ITEM})
EXTRA = """这次需要逐项给出独立决定。上次动作对应同一份原稿和同一模型，若提供则只列转附记的原序号，未列的次因当时保留。上次动作可能正确或错误，按证据核对。有上次动作时，各项 revision 填 same 表示维持该条的上次动作，或 change 表示你发现该条当时不合适并决定改动。上次动作未提供时每项均填 hidden。move 始终填本次是否转附记。"""


def actions():
    number.review.check()
    hm.check()
    slots, _ = number.review.targets()
    slots.update(hm.hm.eligible())
    out = {}
    for source, jobs in (
        (number.review.DOC, r.plan(number.review.targets()[0])),
        (hm.DOC, hm.hm.design()),
    ):
        data = h.get(source)
        rows = data["models"] if source == number.review.DOC else data
        for k, (s, a, rep) in jobs.items():
            if a == "B" and rep == 1:
                need(not rows[k]["issue"] and s not in out)
                out[s] = r.t.edit.inspect(slots[s], {"move": rows[k]["marks"]["move"]})
    need(out.keys() == {s for s, ix in slots.items() if ix} and len(out) == 33)
    return out


def sources(root):
    lab, fresh = root.parent / "v4-all-1221", root / "isolated233"
    need(
        number.review.recover(lab, fresh, root / "symptom235a")
        == h.get(number.review.DOC)
    )
    need(hm.recover(root / "symptom238a") == h.get(hm.DOC))
    old = r.sources(lab, fresh)
    new = hm.hm.sources()
    need(not old.keys() & new.keys())
    all_papers = {**old, **new}
    return {s: {**all_papers[s], "previous": m} for s, m in actions().items()}


def design():
    rng = Random(SEED)
    jobs = []
    slots = sorted(actions())
    for rep in (1, 2):
        order = slots.copy()
        rng.shuffle(order)
        for s in order:
            jobs.extend([s, a, rep] for a in rng.sample("IS", 2))
    return r.t.numbered(jobs)


def prompt(paper, arm):
    need(arm in ("I", "S"))
    prior = h.encode(paper["previous"]) if arm == "S" else "未提供"
    msg = r.packet(paper, "C") + "\n" + EXTRA + "\n上次转附记序号：" + prior
    h.safe(msg)
    return msg


def evaluate(paper, arm, answer):
    need(arm in ("I", "S"))
    need(
        type(answer) is dict
        and answer.keys() == {"items"}
        and type(answer["items"]) is list
    )
    rows = answer["items"]
    need(all(type(x) is dict and x.keys() == ITEM["properties"].keys() for x in rows))
    clean = {"items": [{k: v for k, v in x.items() if k != "revision"} for x in rows]}
    shifted = False
    try:
        marks = r.mapped(paper, clean)
    except ValueError:
        marks = number.repair(paper, clean, "Q")
        shifted = True
    previous = r.t.edit.inspect(
        r.t.edit.secondaries(paper), {"move": paper["previous"]}
    )
    changes = []
    for row, (i, *_) in zip(rows, marks["quotes"], strict=True):
        value = "hidden"
        if arm == "S":
            changed = (i in previous) != row["move"]
            value = "change" if changed else "same"
            if changed:
                changes.append(i)
        need(row["revision"] == value)
    return {**marks, "shifted": shifted, "changes": changes}


def setup(papers):
    jobs = design()
    need(len(jobs) == 132)
    prompts = {k: prompt(papers[s], a) for k, (s, a, _) in jobs.items()}
    shapes = dict.fromkeys("IS", SHAPE)
    need(len(set(prompts.values())) == 66)
    seal = h.digest([jobs, prompts, shapes, h.EXECUTOR, "high"])
    return jobs, prompts, shapes, seal


def execute(root, *, run=False):
    papers = sources(root)
    batch = setup(papers)

    def inspect(paper, arm, x):
        marks = evaluate(paper, arm, x)
        number.review.revised(paper, marks["move"])
        return marks

    return r.batch_reviews(
        papers, batch, root / "self244a", SIGN, inspect, 256, run=run
    )
