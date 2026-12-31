"""R431. Transpose only the two keyed registrations in an otherwise identical prompt."""

import json
from random import Random

from scripts import change_review as previous

t, h, need = previous.old, previous.h, previous.need
DOC = previous.DOC.with_name("REGISTRATION_ORDER.json")
DIGEST = "bf3ee6f33d729ce33803e2508a944e89e61d59c513e96a2d740d5bc4037a5f7d"
FOLDER = "registration431"
SEED = 202701431
KEYS = ("第一次登记", "第二次登记")


def transpose(text):
    head, sep, body = text.rpartition("\n")
    data = json.loads(body)
    need(
        sep
        and t.ASK in head
        and list(data)[-2:] == list(KEYS)
        and h.encode(data) == body
    )
    labels = [data.pop(k) for k in KEYS]
    for row in labels:
        need(
            row.keys() == {"service", "dispatch"}
            and row["dispatch"] in ("send", "hold")
        )
    need(labels[0]["service"] != labels[1]["service"])
    suffix = [
        h.encode(k) + ":" + h.encode(v) for k, v in zip(KEYS, labels, strict=True)
    ]
    start = head + sep + h.encode(data)[:-1] + ","
    need(start + ",".join(suffix) + "}" == text)
    out = start + ",".join(suffix[::-1]) + "}"
    need(json.loads(out.rsplit("\n", 1)[-1]) == json.loads(body))
    need(len(out.encode("utf8")) == len(text.encode("utf8")))
    h.safe(out)
    return out, [v["service"] for v in labels]


def order(keys):
    rng = Random(SEED)
    keys = sorted(keys)
    rng.shuffle(keys)
    first = {k: ("AB" if i % 2 == 0 else "BA") for i, k in enumerate(keys)}
    jobs = []
    for rep in "12":
        rng.shuffle(keys)
        for k in keys:
            for a in first[k] if rep == "1" else first[k][::-1]:
                jobs.append([k + a + rep, "J"])
    return t.session.layout.numbered(jobs)


def prepare():
    source, stages = previous.prepare()
    need(h.digest(source) == previous.DIGEST)
    regs = {}
    texts = {}
    for j, (k, a) in source["jobs"].items():
        if a != "J":
            continue
        task = stages[j]
        need(task.seal() == source["seal"][j])
        before = task.prompts[j]
        after, regs[k] = transpose(before)
        texts[k] = {"A": before, "B": after}
    jobs = order(texts)
    tasks = {
        j: t.task(j, jobs[j], source["names"], texts[name[:-2]][name[-2]])
        for j, (name, _) in jobs.items()
    }
    need(len(regs) == 17 and len(tasks) == 68)
    return {
        "source": previous.DIGEST,
        "seed": SEED,
        "version": source["version"],
        "names": source["names"],
        "registrations": regs,
        "jobs": jobs,
        "seal": {j: v.seal() for j, v in tasks.items()},
    }, tasks


def collect():
    return prepare()[0]


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and data == collect())
    return data


def play(root, run=False):
    plan, tasks = prepare()
    need(h.digest(plan) == DIGEST and plan == h.get(DOC))
    return t.play_tasks(plan, tasks, root / FOLDER, run)
