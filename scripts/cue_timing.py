"""R394. Add signed event time only after presenting the exact same two sources."""

import re
import shutil
import subprocess
from random import Random

from scripts import alert_starts as alerts
from scripts import startup_review as review

h, need, arch = review.h, review.need, review.arch
DOC = alerts.DOC.with_name("CUE_TIMING.json")
DIGEST = "6ffae433804605bcd3e56c51cc2f73196167daa184f81d143cc747ac492be624"
FOLDER = "cue394"
SEED = 202612394
NOTE = "同一服务的追踪变化和指标异常可能记录同一次失败，若只有同侧症状，请检查能否据此确定派给谁。"
EXTRA = """下面是事后补充摘要，各字段为空表示未提供。告警指首次在过去60秒至少有三条不同追踪报错的时刻，按记录结束的整秒汇总。接口票按该窗报错操作名映射的目标服务计，每条追踪对每个目标最多算一次，未知票按有未解析操作的追踪数计。启动服务指截至告警后30秒的最近150秒内唯一出现明确启动词的服务，此前150秒该服务有日志且无明确启动词。秒差为这个启动窗口内首条明确启动词的事件秒减告警时刻，负值在前，零为告警后的第一秒。启动本身不能证明故障。"""


def facts():
    rows = alerts.verified()
    times = alerts.t.verified()["cases"]
    out = {}
    for k, item in rows.items():
        pick = item["windows"]["wait"]["pick"]
        vote = times[k]["trigger"]["rpc"]
        if not pick or pick != vote["pick"]:
            continue
        delay = min(v for v in item["marks"][pick] if -120 <= v < 30)
        out[k] = {
            "votes": vote["votes"],
            "unknown": vote["unknown"],
            "cue": pick,
            "offset": delay,
        }
    need(len(out) == 12)
    return out


def schedule(pages):
    rng = Random(SEED)
    keys = sorted(pages)
    need(len(keys) % 4 == 0)
    rng.shuffle(keys)
    order = {}
    for i in range(0, len(keys), 4):
        arms = list("ABCD")
        rng.shuffle(arms)
        for j, k in enumerate(keys[i : i + 4]):
            order[k] = arms[j:] + arms[:j]
    first = [[k, a + "1"] for k in keys for a in order[k]]
    second = [
        [k, a + "2"]
        for k in reversed(keys)
        for a in reversed(order[k])
        if a in "CD" or pages[k]["conflict"]
    ]
    return review.layout.numbered(first + second)


def prompt(paper, info, arm):
    need(arm in list("ABCD"))
    block = {
        "接口票": info["votes"] if arm != "A" else None,
        "未知票": info["unknown"] if arm != "A" else None,
        "启动服务": info["cue"] if arm in "CD" else None,
        "秒差": info["offset"] if arm == "D" else None,
    }
    text = "\n".join(
        [
            review.QINTRO,
            NOTE,
            EXTRA,
            review.focus.instructions("C"),
            review.focus.END,
            h.encode({**paper, "补充": block}),
        ]
    )
    h.safe(text)
    need(
        not re.search(
            r"(?i)\b[qu]\d{3}\b|[0-9]{10,}|re[23]ob_|\.parquet|root_cause|inject_time",
            text,
        )
    )
    return text


def prepare(root):
    inputs = facts()
    rows, cards = arch.extract(root)
    queue = arch.s.inputs()
    names = queue[next(iter(inputs))]["services"]
    shape = review.focus.shape(names, "C")
    pages = {}
    papers = {}
    for k, info in inputs.items():
        obs = queue[k]
        need(obs["services"] == names)
        paper = {
            "候选": names,
            "metrics": obs["metrics"],
            "samples": obs["samples"],
            "初次登记": {**cards[k, "first"], "dispatch": rows[k]["first"]["dispatch"]},
            "追踪": obs["trace"],
            "复核登记": {**cards[k, "A1"], "dispatch": rows[k]["A1"]["dispatch"]},
        }
        papers[k] = paper
        visible = [
            n
            for n, r in enumerate(obs["trace"], 1)
            if alerts.a.rpc.mapping(r["operation"], names) == info["cue"]
        ]
        pages[k] = {
            **info,
            "source": h.digest(paper),
            "visible": visible,
            "conflict": info["cue"] != rows[k]["A1"]["service"],
            **{
                key: {f: rows[k][step][f] for f in ("service", "dispatch")}
                for key, step in (("first", "first"), ("last", "A1"))
            },
        }
    jobs = schedule(pages)
    prompts = {j: prompt(papers[k], pages[k], arm[0]) for j, (k, arm) in jobs.items()}
    need(len(jobs) == 80 and h.EXECUTOR == "gpt-6.2-sol")
    task = review.layout.Stage(
        h.EXECUTOR, shape, jobs, prompts, lambda _, v: arch.s.record(v, shape)
    )
    return {
        "sources": [
            alerts.DIGEST,
            alerts.t.DIGEST,
            arch.prior.DIGEST,
            arch.s.DIGEST,
            arch.s.INPUT,
        ],
        "version": review.w.r.engine.VERSION,
        "seed": SEED,
        "names": names,
        "pages": pages,
        "jobs": jobs,
        "seal": task.seal(),
    }, task


def collect(root):
    return prepare(root)[0]


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and data["jobs"] == schedule(data["pages"]))
    inputs = facts()
    need(inputs.keys() == data["pages"].keys())
    for k, v in inputs.items():
        need(all(data["pages"][k][f] == val for f, val in v.items()))
    return data


def play(root, run=False):
    plan, task = prepare(root)
    need(h.encode(plan) == h.encode(verified()))
    if run:
        need(
            subprocess.check_output(
                [shutil.which("codex"), "--version"], text=True
            ).strip()
            == plan["version"]
        )
    part, _ = review.serial.play(task, root / FOLDER, run)
    return {"input": DIGEST, "part": part}
