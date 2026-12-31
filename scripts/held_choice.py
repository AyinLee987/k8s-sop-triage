"""R381. Re-run a handoff with just one previously deferred field varied."""

import re
from random import Random

from scripts import dispatch_mask as old

h, need, lock, runner = old.h, old.need, old.lock, old.runner
DOC = old.DOC.with_name("HELD_CHOICE.json")
DIGEST = "e49dcd9ccdeb920070c375bb603c8e119d0a39eb2a874e87563d5e82f2858b9d"
SEED = 202612381
FOLDER = "hold381"
TASK = """线上商城值班交接。上一班暂缓派单，登记的首选只供参考，空值表示未展示。现在已补充日志。只按提供的观测判断哪个候选服务最可能自身出现故障，记录报错的一方也可能被波及。service 必须选候选中的一个原名。dispatch 填 send 表示证据足以按这个故障源直接派单，尚不能直接派单则填 hold。不调用工具，无需解释。"""


def select(prior):
    keys = sorted({k for k, _ in prior})
    need(set(prior) == {(k, a) for k in keys for a in "TM"})
    out = {}
    for key in keys:
        both = [prior[key, a] for a in "TM"]
        if (
            all(v and v["dispatch"] == "hold" for v in both)
            and both[0]["service"] != both[1]["service"]
        ):
            out[key] = {a: prior[key, a]["service"] for a in "TM"}
    return out


def materials():
    _, prior = lock.registered()
    chosen = select(prior)
    names, tables = lock.r.data.prepare()
    logs = lock.logs.verified()
    obs = {k: {"追踪": tables[k]["T"], "日志": logs[k]["services"]} for k in chosen}
    return names, chosen, obs


def prompt(names, choices, obs, arm):
    need(arm in ("T", "M", "N") and set(choices) == {"T", "M"})
    need(set(choices.values()) <= set(names) and choices["T"] != choices["M"])
    need(set(obs) == {"追踪", "日志"})
    obj = {"候选": names, "前次暂缓首选": choices.get(arm), "观测": obs}
    text = TASK + "\n" + old.NOTES["R"] + "\n" + h.encode(obj)
    h.safe(text)
    need(
        not re.search(
            r"(?i)re[23]ob_|\.parquet|root_cause|inject_time|\b[qu][0-9]{3}\b|[0-9]{10,}",
            text,
        )
    )
    return text


def decode(names, item):
    need(type(item) is dict and set(item) == {"service", "dispatch"})
    need(item["service"] in names and item["dispatch"] in ("send", "hold"))
    return item


def schedule(keys, rep):
    need(rep in (1, 2))
    rng = Random(SEED)
    seq = sorted(keys)
    rng.shuffle(seq)
    return [[k, a] for k in seq for a in rng.sample("TMN", 3)[:: 1 if rep == 1 else -1]]


def prepare():
    names, chosen, obs = materials()
    stages = []
    need(h.EXECUTOR == "gpt-6.2-sol" and len(chosen) <= 30)
    schema = h.schema(service=names, dispatch=["send", "hold"])
    for i in (1, 2):
        jobs = runner.q.t.numbered(schedule(chosen, i))
        texts = {s: prompt(names, chosen[k], obs[k], a) for s, (k, a) in jobs.items()}
        stages.append(
            runner.q.t.Stage(
                h.EXECUTOR, schema, jobs, texts, lambda _, v: decode(names, v)
            )
        )
    plan = {
        "source": [
            lock.FIRST_DIGEST,
            lock.logs.DIGEST,
            lock.r.data.status_archive.DIGEST,
        ],
        "cases": chosen,
        "observations": {k: h.digest(v) for k, v in obs.items()},
        "passes": [{"jobs": s.jobs, "seal": s.seal()} for s in stages],
    }
    return plan, stages


def collect():
    return prepare()[0]


def verified():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST and obj == collect())
    return obj
