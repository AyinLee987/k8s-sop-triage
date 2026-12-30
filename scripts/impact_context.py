"""R279. Cross failure telemetry omission and historical answer instructions."""

from __future__ import annotations

import re
from random import Random

from scripts import impact_period as prior

h, need = prior.h, prior.need
SEED = 2026123279
SIGN = "73e2378c912bc9fc31d80c04b5e4d31a85c1c744a7bfbcb5e7e7490f793fdac3"
ARMS = ("full", "stats", "writing", "both")
CHECKS = ("FL08-r1", "FL08-r3", "FV02-r1", "H27", "H17")
FV08 = ("N002", "N003", "N005")
HEADER = "监控看到的用户侧情况："
START = "排查分两步做"
SERVER = re.compile(r"(?:前端返回 HTTP 5xx 共 [0-9]+ 次。|返回 500 的请求 [0-9]+ 个；)")
CHECKOUT = re.compile(
    r"(?<=次)，失败 [0-9]+ 次(?:（[^。\n]*）)?。(?:其中 [0-9]+ 次前端 HTTP 500 对应卡种拒收（按请求编号核对）。)?\Z"
)


def names():
    payment = [
        "P" + j for j, k in prior.prior.prev.labels().items() if k.startswith("FL09")
    ]
    need(len(payment) == 8)
    return (*FV08, *payment, *CHECKS)


def target(k):
    need(k in names())
    if k in FV08:
        return 3
    return 2 if k.startswith("P") else None


def remove_stats(ticket):
    lines = ticket.split("\n")
    numbers = [i for i, line in enumerate(lines) if line.startswith(HEADER)]
    need(len(numbers) == 1)
    i = numbers[0]
    raw = lines[i]
    stripped, a = SERVER.subn("", raw)
    stripped, b = CHECKOUT.subn("。", stripped)
    need(a == b == 1 and "失败" not in stripped and "HTTP" not in stripped)
    need(re.search(r"下单 [0-9]+ 次。\Z", stripped) and "毫秒" in stripped)
    lines[i] = stripped
    return "\n".join(lines)


def remove_writing(ticket):
    end = prior.base.FORMAT_V4
    need(ticket.count(START) == ticket.count(end) == 1)
    i, j = ticket.index(START), ticket.index(end) + len(end)
    need(i < j)
    return ticket[:i] + ticket[j:]


def prompt(packet, arm):
    need(arm in ARMS)
    t = packet["工单"]
    if arm in ("stats", "both"):
        t = remove_stats(t)
    if arm in ("writing", "both"):
        t = remove_writing(t)
    return prior.TASK + "\n\n" + h.encode({**packet, "工单": t})


def design():
    keys = names()
    rng = Random(SEED)
    jobs = []
    for rep in (1, 2):
        for key in rng.sample(keys, len(keys)):
            jobs.extend([key, a, rep] for a in rng.sample(ARMS, len(ARMS)))
    return prior.base.review.t.numbered(jobs)


def archive(root):
    x = prior.archive(root)
    y = prior.prior.prev.materials(root)
    data = {k: (y[k[1:]] if k.startswith("P") else x[k]) for k in names()}
    for k, v in data.items():
        idx = target(k)
        if idx is not None:
            row = v["初稿"][idx - 1]
            need(
                row["index"] == idx
                and row["role"] == "secondary"
                and "paymentservice" in row["object"]
            )
        t = v["工单"]
        need(remove_stats(remove_writing(t)) == remove_writing(remove_stats(t)))
    return data


def setup(packets):
    jobs = design()
    need(packets.keys() == set(names()) and len(jobs) == 128)
    prompts = {j: prompt(packets[k], a) for j, (k, a, _) in jobs.items()}
    need(len(set(prompts.values())) == 64)
    for p in prompts.values():
        h.safe(p)
    shapes = dict.fromkeys(ARMS, prior.SHAPE)
    seal = h.digest([jobs, prompts, shapes, h.EXECUTOR, "high"])
    return jobs, prompts, shapes, seal


def execute(root, *, run=False):
    data = archive(root)
    return prior.base.review.batch_reviews(
        data,
        setup(data),
        root / "context279a",
        SIGN,
        lambda packet, arm, x: prior.decode(packet, "extract", x),
        128,
        run=run,
    )
