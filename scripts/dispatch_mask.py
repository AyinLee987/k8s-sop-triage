"""R380. Regenerate the observations available at each willing dispatch only."""

import re
from collections import Counter
from random import Random

from scripts import early_owner as runner
from scripts import queue_sessions as queue
from scripts import rpc_result as rpc

h, need, lock = rpc.h, rpc.need, rpc.lock
DOC = rpc.DOC.with_name("DISPATCH_MASK.json")
DIGEST = "e97f8a81cc98f74c79e53e53a4ffc7634ae8d5eeab51aff4f368b5a707b079f2"
FOLDER = "blind380"
UNSURE = "unknown"
SEED = 202612380
INSTRUCTION = """在线商店值班交接。请仅凭观测独立判断哪一个候选服务最可能自身出现故障。目标是故障源，首查对象、代为记录报错或受影响的一方未必是故障源。派单栏若有值，是同事准备派给的服务，可能有误。空值表示不显示。service 填最可能的故障源原名，证据不足以选出一个就填 unknown。无需解释，不执行命令。"""
NOTES = {
    "Q": """metrics 是分界后相对于分界前最突出的 20 项指标。score 是后窗最大值相对前窗中位数的偏移除以前窗四分位距，零尺度按 1 处理。两窗各取最多 600 行，samples 给出实有行数。排名靠前可能只因基数小，未列不等于正常。""",
    "R": """追踪按分界前后各 600 秒汇总。每行是记录所属服务、操作标识、前窗、后窗、变化分。窗口依次是记录条数、报错条数、状态缺失数，空值表示缺测。变化分是 P90 耗时倍数加错误比例增量的十倍，列前 20 行。日志按记录方给出前后窗 [总行数, 命中固定报错词的行数]，词面命中不一定有故障，未命中不等于正常。""",
}


def packets():
    pages = queue.inputs()
    first, _ = queue.selection(pages, queue.verified()["first"])
    reg, prior = lock.registered()
    names, tables = lock.r.data.prepare()
    need(len(names) == 16 and UNSURE not in names)
    logs = lock.logs.verified()
    saved = h.get(rpc.DOC)
    need(h.digest(saved) == rpc.DIGEST)
    last = lock.read(saved["last"], reg["jobs"], reg["seal"], names)
    rows = {}
    for key, row in first.items():
        if row["dispatch"] == "send":
            page = pages[key]
            need(page["services"] == names)
            rows[key] = {
                "series": "Q",
                "case": key,
                "step": 1,
                "service": row["service"],
                "prior": None,
                "observed": {"metrics": page["metrics"], "samples": page["samples"]},
            }
    for (key, version), row in last.items():
        if version in ("ML", "TL") and row["dispatch"] == "send":
            arm = version[0]
            before = prior[key, arm]
            rows[key + arm] = {
                "series": arm,
                "case": key,
                "step": 2,
                "service": row["service"],
                "prior": before["service"] if before["dispatch"] == "send" else None,
                "observed": {"追踪": tables[key][arm], "日志": logs[key]["services"]},
            }
    need(Counter(r["series"] for r in rows.values()) == {"Q": 39, "T": 25, "M": 16})
    return names, dict(sorted(rows.items()))


def prompt(names, row, arm):
    need(arm in ("A", "B") and row["service"] in names)
    obs = row["observed"]
    q = row["series"] == "Q"
    need(set(obs) == ({"metrics", "samples"} if q else {"追踪", "日志"}))
    paper = {"候选": names, "派单": row["service"] if arm == "A" else None, "观测": obs}
    text = INSTRUCTION + "\n" + NOTES["Q" if q else "R"] + "\n" + h.encode(paper)
    h.safe(text)
    need(
        not re.search(
            r"(?i)re[23]ob_|\.parquet|root_cause|inject_time|\b[qu][0-9]{3}\b|[0-9]{10,}",
            text,
        )
    )
    return text


def decode(names, answer):
    need(
        type(answer) is dict
        and set(answer) == {"service"}
        and answer["service"] in [*names, UNSURE]
    )
    return answer


def stage(names, rows, rep):
    need(rep in (1, 2) and len(rows) % 2 == 0 and h.EXECUTOR == "gpt-6.2-sol")
    keys = sorted(rows)
    rng = Random(SEED)
    rng.shuffle(keys)
    sequence = ["AB", "BA"] * (len(keys) // 2)
    rng.shuffle(sequence)
    jobs = runner.q.t.numbered(
        [
            [key, a]
            for key, seq in zip(keys, sequence, strict=True)
            for a in (seq if rep == 1 else seq[::-1])
        ]
    )
    schema = h.schema(service=[*names, UNSURE])
    texts = {k: prompt(names, rows[key], arm) for k, (key, arm) in jobs.items()}
    return runner.q.t.Stage(
        h.EXECUTOR, schema, jobs, texts, lambda _, v: decode(names, v)
    )


def prepare():
    names, rows = packets()
    stages = [stage(names, rows, i) for i in (1, 2)]
    plan = {
        "sources": [queue.DIGEST, rpc.DIGEST, lock.logs.DIGEST],
        "dispatches": {
            k: {
                **{z: v for z, v in row.items() if z != "observed"},
                "observed": h.digest(row["observed"]),
            }
            for k, row in rows.items()
        },
        "tasks": [{"seal": s.seal(), "jobs": s.jobs} for s in stages],
    }
    return plan, stages


def collect():
    return prepare()[0]


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and data == collect())
    return data


def play(root, rep, run=False):
    need(rep in (1, 2))
    plan, stages = prepare()
    need(h.digest(plan) == DIGEST and plan == h.get(DOC))
    records = runner.play(root / FOLDER / str(rep), stages[rep - 1], run)
    return {"plan": DIGEST, "rep": rep, "records": records}
