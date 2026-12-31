"""R399. Can an auditor keep an accurate override of a willing but wrong assignment?"""

import json
import shutil
import subprocess
from random import Random

from scripts import cue_withdrawal as audit
from scripts import rpc_tables
from scripts import startup_review_run as prior

t, h, need = prior.t, prior.h, prior.need
DOC = t.DOC.with_name("OVERRIDE_AUDIT.json")
DIGEST = "dbd8494346f5da286c008802b381b89f11deb9bbdfe09bb330c7a2250792eccf"
SEED = 202701399
FOLDER = "override399"
ACTIONS = ("keep", "repeat", "hide_start")
RULE = (
    audit.RULE.split("隐藏只影响补充摘要", 1)[0]
    + """隐藏只影响补充的启动服务，原始观测和两次登记始终保留。
action 只填一个选项。keep 保留意见，repeat 原样重判，hide_start 隐去启动服务再重判。evidence 用一两句说明可核对的理由，不输出推理过程。"""
)


def schedule(pages):
    keys = sorted(k for k, p in pages.items() if p["real"] and p["swap"])
    need(len(keys) == 42)
    rng = Random(SEED)
    rng.shuffle(keys)
    by_key = {k: ("BC" if i % 2 == 0 else "CB") for i, k in enumerate(keys)}
    out = []
    for step in ("1", "2"):
        rng.shuffle(keys)
        for k in keys:
            ab = by_key[k] if step == "1" else by_key[k][::-1]
            out.extend([[k, arm + step] for arm in ab])
    return t.layout.numbered(out)


def prepare(root):
    plan, old = t.prepare(root)
    need(h.encode(plan) == h.encode(t.verified()))
    part, raw = t.serial.play(old, root / t.FOLDER, False)
    packet = {"input": t.DIGEST, "part": part}
    need(h.digest(packet) == prior.DIGEST)
    saved, usage = prior.unpack(plan, packet)
    need(usage["valid"] == usage["total"] == 168)
    jobs = schedule(plan["pages"])
    schema = h.schema(action=list(ACTIONS), evidence="string")
    texts = {}
    features = {}
    originals = {tuple(v): old.prompts[j] for j, v in old.jobs.items()}
    trailer = "\n".join([t.focus.instructions("C"), t.focus.END])
    for j, (key, slot) in jobs.items():
        arm = slot[0]
        p = plan["pages"][key]
        prefix, line = originals[key, arm].rsplit("\n", 1)
        need(prefix.endswith(trailer))
        paper = json.loads(line)
        marker = paper["启动服务"]
        need(marker == p["real" if arm == "B" else "swap"])
        reply = raw[key, arm]
        need(h.digest(reply) == saved[key][arm]["sha"])
        subject = {**paper, "交接复核意见": reply}
        texts[j] = audit.validate(
            prefix.removesuffix(trailer) + RULE + "\n" + h.encode(subject)
        )
        first = paper["追踪"][0]
        method = first["operation"] if isinstance(first, dict) else first[1]
        logs = paper.get("日志")
        counts = None if logs is None else logs.get(marker, [[0, 0], [0, 0]])[1][0]
        features.setdefault(key, {})[arm] = {
            "first": rpc_tables.mapping(method, plan["names"]),
            "log_lines": counts,
        }
    stage = audit.task(schema, jobs, texts)
    need(len(jobs) == 168 and h.EXECUTOR == "gpt-6.2-sol")
    return {
        "sources": [t.DIGEST, prior.DIGEST],
        "version": plan["version"],
        "seed": SEED,
        "names": plan["names"],
        "features": features,
        "jobs": jobs,
        "seal": stage.seal(),
    }, stage


def collect(root):
    return prepare(root)[0]


def verified():
    d = h.get(DOC)
    need(h.digest(d) == DIGEST and d["sources"] == [t.DIGEST, prior.DIGEST])
    need(schedule(t.verified()["pages"]) == d["jobs"])
    return d


def play(root, run=False):
    data, stage = prepare(root)
    need(h.encode(data) == h.encode(verified()))
    if run:
        need(
            subprocess.check_output(
                [shutil.which("codex"), "--version"], text=True
            ).strip()
            == data["version"]
        )
    answers, _ = t.serial.play(stage, root / FOLDER, run)
    return {"input": DIGEST, "part": answers}
