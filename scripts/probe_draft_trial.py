"""R215. Match R214's natural G with a projection retaining the same proposed actions."""

import json
from random import Random

from scripts import probe_page_score as pages

base = pages.trial
h, require = base.h, base.require
SEED = 2026123215
MARK = "旧稿（仅作记录）"
ARMS = ("G", "M")


def design():
    rng = Random(SEED)
    ids = list(range(2, 14))
    rng.shuffle(ids)
    menus = list(base.MENUS) * 6
    rng.shuffle(menus)
    jobs = []
    for i, m in zip(ids, menus, strict=True):
        pair = [[i, a, m] for a in ARMS]
        rng.shuffle(pair)
        jobs.extend(pair)
    return base.t.live.numbered(jobs)


def project(record):
    body, pageset = record
    prefix, old = body.split("\n" + MARK)
    draft = base.validate(json.loads(old), "C")
    require(all("探针" in draft[k]["why"] for k in base.old.LANES))
    brief = {k: {n: draft[k][n] for n in ("lead", "network")} for k in base.old.LANES}
    return prefix + "\n" + MARK + h.encode(brief), pageset


def prepare():
    old, material, sign = base.prepare()
    require(sign == pages.SIGN)
    keys = {tuple(v): k for k, v in old.items()}
    full = base.materials()
    jobs = design()
    data = {}
    for k, (i, a, m) in jobs.items():
        record = full[i] if a == "G" else project(full[i])
        data[k] = base.inputs(record, "G", m)
        orig = material[keys[i, "G", m]]
        require((a == "G") == (orig == data[k]))
        require(
            orig["replies"] == data[k]["replies"]
            and orig["schema"] == data[k]["schema"]
        )
    return jobs, data, h.digest([jobs, data])


def session(folder, packet, arm, *, audit):
    require(arm in ARMS)
    return base.session(folder, packet, "G", audit=audit)
