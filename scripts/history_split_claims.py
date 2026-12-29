"""R206. Repeat the joint review or request only one named secondary per call."""

from random import Random

from scripts import history_quota_score as prior

t = prior.task
h, require, ROOT = t.h, t.require, t.ROOT
SEED = 2026123206
SLOTS = ("FL04-r2", "FV02-r3", "FV08-r2")
FOCUS = "本次只返回针对根因表第 {} 项的清单提醒，不输出正文或其他条目的提醒，该项不满足提醒条件就返回空数组。"


def plan():
    records, _ = prior.design()
    slots = sorted(
        s for s in t.x.task.roster() if sum(k.startswith(s + ".") for k in records) == 2
    )
    require(slots == list(SLOTS))
    rng = Random(SEED)
    jobs = []
    for rep in (1, 2):
        batch = []
        for s in slots:
            for arm in ("M", "V"):
                ids = [row["原序号"] for row in t.appendix(records, s, arm)]
                require(ids == [2, 3])
                batch.extend([s, [arm, i], rep] for i in (0, *ids))
        rng.shuffle(batch)
        jobs.extend(batch)
    return t.x.live.numbered(jobs)


def prepare(path):
    base = t.prepare(path)
    require(base.seal()["sign"] == prior.LOCK)
    old = {tuple(v): k for k, v in base.jobs.items()}
    jobs = plan()
    prompts = {}
    keys = {}
    for k, (s, (a, i), rep) in jobs.items():
        keys[k] = old[s, a, rep]
        prompts[k] = base.prompts[keys[k]] + ("\n" + FOCUS.format(i) if i else "")
        h.safe(prompts[k])
    return t.x.live.Stage(
        h.EDITOR, base.schema, jobs, prompts, lambda k, v: base.decode(keys[k], v)
    )
