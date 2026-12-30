"""R280. Keep telemetry intact and vary the phenomena reported by the caller."""

from random import Random

from scripts import impact_context as q

h, need = q.h, q.need
SEED = 2026123280
SIGN = "8c6fcd6c0efd0667af958b7d5103dd541d712949f50029cf380f87d582166689"
ARMS = ("base", "source")
OLD = "但没有报错"
NEW = "也出现了下单失败"
RULE = "本单所报症状仅指工单“用户反馈”一行中用户明确说出现的现象，排除否定或只在猜测的内容，监控用于核对事实及另记影响，不自行扩大本单范围。"


def added(packet):
    ticket = packet["工单"]
    rows = [t for t in ticket.splitlines() if "用户反馈：" in t]
    need(len(rows) == 1 and OLD in rows[0].split("用户反馈：", 1)[1])
    need(ticket.count(OLD) == 1 and NEW not in ticket)
    return {**packet, "工单": ticket.replace(OLD, NEW)}


def prompt(packet, arm, mode):
    need(arm in ARMS and mode in ("old", "added"))
    data = added(packet) if mode == "added" else packet
    task = q.prior.TASK
    if arm == "source":
        task += "\n" + RULE
    return task + "\n\n" + h.encode(data)


def design():
    gen = Random(SEED)
    items = [
        (k, m)
        for k in q.names()
        for m in (("old", "added") if q.target(k) else ("old",))
    ]
    jobs = []
    for rep in (1, 2):
        for k, mode in gen.sample(items, len(items)):
            jobs.extend([k + "_" + mode, a, rep] for a in gen.sample(ARMS, len(ARMS)))
    return q.prior.base.review.t.numbered(jobs)


def setup(packets):
    jobs = design()
    need(len(jobs) == 108 and packets.keys() == set(q.names()))
    data = {}
    prompts = {}
    for j, (slot, arm, _) in jobs.items():
        k, mode = slot.rsplit("_", 1)
        p = packets[k]
        data[slot] = added(p) if mode == "added" else p
        msg = prompt(p, arm, mode)
        if arm == "base":
            need(msg == q.prompt(data[slot], "full"))
        h.safe(msg)
        prompts[j] = msg
    need(len(data) == 27 and len(set(prompts.values())) == 54)
    shapes = dict.fromkeys(ARMS, q.prior.SHAPE)
    seal = h.digest([jobs, prompts, shapes, h.EXECUTOR, "high"])
    return data, (jobs, prompts, shapes, seal)


def execute(root, *, run=False):
    data, batch = setup(q.archive(root))
    return q.prior.base.review.batch_reviews(
        data,
        batch,
        root / "feedback280a",
        SIGN,
        lambda p, a, x: q.prior.decode(p, "extract", x),
        128,
        run=run,
    )
