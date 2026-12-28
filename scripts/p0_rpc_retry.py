"""Counterfactual continuations with a fixed, explicitly public decision prefix."""

from __future__ import annotations

import random

from scripts import p0_rpc_trial as trial
from scripts.harness_audit import verify_session
from scripts.harness_session import call, digest, encode, schema
from scripts.harness_transfer import pairwise
from scripts.p0_reachability import compatible
from scripts.p0_step_trial import seal

SEED = 2026122811
EARLY = ["first_peak", "first_direct", "first_callbacks"]
LATE = ["second_old", "second_swap"]
FINAL = ["ordinary", "reminder"]
ANSWER = schema(
    keep=trial.SUBSETS, lead=list("0BHQR"), action=["stop"], reason="string"
)
RESUBMIT = """现在进行离线交卷复核，不允许再查，即使旧轨迹尚有次数。根据已经读到的材料，重新提交当前证据允许的全部候选 keep 和其中的优先核查对象 lead。keep 用字母顺序连写，无法优先则 lead 填 0。可以保持原提交，也可以修改。action 只能为 stop。reason 简述判据。"""
REMINDER = (
    "逐项核对原提交是否与已见约束冲突，同时检查有没有漏掉仍与全部观测相容的解释。"
)


def select(data, paths):
    """Select using the final visible evidence only; hidden pages are never consulted."""
    multi = []
    errors = set()
    seen = []
    for n, (i, p) in enumerate(paths):
        reads = tuple(k["read"] for k in p["history"])
        shown = {k["read"]: k["value"] for k in p["history"]}
        obs = data[i][0]
        if obs != p["initial"]:
            raise ValueError("wrong ticket")
        allowed = compatible(obs, shown, reads)
        correct = allowed == set(p["submitted"]["keep"])
        if len(reads) == 2 and reads[0] == "peak" and len(allowed) > 1 and correct:
            multi.append(n)
        if len(allowed) == 1:
            key = reads, tuple(sorted(allowed))
            seen.append((n, key, correct))
            if not correct:
                errors.add(key)
    finals = [[n, correct] for n, key, correct in seen if key in errors]
    if (
        len(multi) != 6
        or len({paths[n][0] for n in multi}) != 6
        or len(finals) != 15
        or sum(not correct for _, correct in finals) != 2
    ):
        raise ValueError("cohort mismatch")
    return multi, finals


def schedule(multi, finals):
    rng = random.Random(SEED)
    order = []
    for rep in (1, 2, 3):
        jobs = [[n, a, rep] for n in multi for a in EARLY + LATE] + [
            [n, a, rep] for n, _ in finals for a in FINAL
        ]
        rng.shuffle(jobs)
        order.append(jobs)
    return order


def prepare(packet, cards, arm):
    history = packet["history"]
    menu = packet["menus"]
    if arm in FINAL:
        parts = [trial.SETTING, RESUBMIT]
        if arm == "reminder":
            parts.append(REMINDER)
        return history, "\n".join([*parts, encode(packet)]), ANSWER
    if len(history) != 2 or history[0]["read"] != "peak":
        raise ValueError("unexpected trajectory")
    if arm in EARLY:
        name = arm.removeprefix("first_")
        prefix = [trial.step(history[0], name, cards)]
    elif arm in LATE:
        name = history[1]["read"]
        if arm == "second_swap":
            name = next(k for k in menu if k not in ("peak", name))
        prefix = [history[0], trial.step(history[1], name, cards)]
    else:
        raise ValueError("unknown intervention")
    return prefix, *trial.request(packet["initial"], menu, prefix)


def retry(data, paths, job, folder, use):
    n, arm, rep = job
    i, p = paths[n]
    obs, cards = data[i]
    prefix, prompt, shape = prepare(p, cards, arm)
    s = use(folder / "a", prompt, shape, fixed_read=True)
    out = trial.valid_result(s["result"], shape)
    if out["action"] != "stop":
        if arm not in EARLY:
            raise ValueError("cannot continue")
        prefix.append(trial.step(out, out["action"], cards))
        prompt, shape = trial.request(obs, p["menus"], prefix)
        s = use(folder / "b", prompt, shape, fixed_read=True)
        out = trial.valid_result(s["result"], shape)
    return [n, arm, rep, trial.final_packet(obs, p["menus"], prefix, out)]


def execute(parent, root, *, audit=True):
    data, _, paths, _ = trial.execute(parent, audit=True)
    multi, finals = select(data, paths)
    plan = schedule(multi, finals)
    if not audit:
        root.mkdir(parents=True, exist_ok=True)
    seal(
        root / "plan.json",
        {
            "inputs": digest([data, paths]),
            "multi": multi,
            "finals": finals,
            "order": plan,
            "protocol": digest([RESUBMIT, REMINDER, ANSWER]),
        },
        audit,
    )
    use = verify_session if audit else call
    actions = []
    for rep, jobs in enumerate(plan, 1):

        def one(index_job, rep=rep):
            index, job = index_job
            return retry(
                data, paths, job, root / f"repeat-{rep}" / f"slot-{index:03d}", use
            )

        block = pairwise(one, enumerate(jobs))
        actions.extend(seal(root / f"block-{rep}.json", block, audit))
    return data, paths, seal(root / "actions.json", actions, audit)
