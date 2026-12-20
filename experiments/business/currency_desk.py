"""Project only the chosen measurements for one bounded diagnostic handoff.

The menu is a replay of a read-only tool budget. The ground truth, other client
calls, checks by the fixture and alternate runs never enter the material.
"""

from __future__ import annotations

import json
import random
from pathlib import Path

from triage.redecision import digest, require

from . import currency_loop as lab

CASES = (
    (1, "block", "direct"),
    (2, "block", "direct"),
    (3, "block", "direct"),
    (2, "queue", "direct"),
    (4, "queue", "direct"),
    (3, "relay", "direct"),
    (4, "relay", "direct"),
    (5, "ok", "direct"),
    (4, "block", "shared"),
    (5, "queue", "shared"),
)
ACTIONS = ("history", "check", "method", "outcome")
TAGS = {"relay": "R", "block": "B", "queue": "Q", "ok": "H"}
ARMS = ("plain", "guided")
_NAMES = {
    "history": "监控归档，第二个事件循环采样器的同窗记录及窗口前的采样状态",
    "check": "独立客户端的附加业务调用，含实际发出时间、响应耗时和线路",
    "method": "两次原业务处理函数的入口至回调耗时",
    "outcome": "两次 RPC 的状态和业务响应校验",
}
_START = """接手一张隔离台架的值班工单。查明两笔请求的等待位置，能排除的才排除。已知以下模型在本次有效，四种互斥情形恰有一种成立。
H 健康。R 转发器暂缓所有经过它的请求。B 货币服务的唯一 Node 工作线程同步停顿，事件循环无法运转。Q 服务在调用原业务处理函数之前异步排队，事件循环仍运转。
两次预热 gRPC 分走两条连接，都通过同一转发器打到同一线程。发生等待时只在一个位置，自观察起点持续约210毫秒，然后全部放行。若有额外请求，它也受途经的同一故障影响。所有路径在无干预时低于10毫秒，调度及计时偏差不足30毫秒。无需解释小幅抖动。健康、转发、阻塞、排队均可成功返回。没有其他故障或副本。
监控用 Node monitorEventLoopDelay，记录同一线程相邻采样点的最大时间间隔，目标每5毫秒采样。面板在本次观察起点执行 reset()，恢复后读数。各采集源时间均相对于同一个起点，以毫秒计。"""
_PLAN = """先核对每项观测覆盖了哪段时间、经过哪些组件。选择能区分剩余解释的观测，留意独立证据能否覆盖同一故障窗口。"""
_FINISH = """交付前逐个核对已排除的解释。负面证据是否真的覆盖了应当看到信号的时段和路径？如有缺口，用剩余查询补证，无法补证时保留相容解释。"""
_FORMAT = """只交一行 JSON，字段 keep 为所有仍与已见证据相容的类别字母组成的字符串（H、R、B、Q 中一个或多个，不要分隔符），reason 用中文简述判断依据和证据的限制，至多180字。"""
_ASK = """先独立判断。本轮可以选一项补查，已能下结论或无需补查则选 0。选择后读取对应字母或 0 的回执再提交暂答。"""
_VERDICT = """现在复核自己的暂答，可以维持或修正。最后一次可选一项之前没查的补查，或选 0 不查。读取回执后提交最终判断。"""


def assignment():
    rng = random.Random(1099)
    ids = iter(rng.sample(range(1000, 10000), 2 * len(CASES)))
    deck = [(i, arm) for i in range(len(CASES)) for arm in ARMS]
    rng.shuffle(deck)
    return {next(ids): pair for pair in deck}


def menu(case):
    return dict(zip("acde", random.Random(8110 + case).sample(ACTIONS, len(ACTIONS)), strict=True))


def cases():
    rows = lab.read_record()["rows"]
    index = {(i // 12 + 1, r["mode"], r["probe"]): r for i, r in enumerate(rows)}
    require(len(index) == 60 and len(set(CASES)) == len(CASES))
    return [index[key] for key in CASES]


def observation(r, action):
    if action == "history":
        return f"另一份直方图在本次起点前已采得 {r['baseline']['ticks']} 个间隔，此后未重置。到恢复后读取，最大间隔 {r['early']} 毫秒。"
    if action == "check":
        route = {"shared": "同一转发器", "direct": "旁路直达，绕开转发器"}[r["probe"]]
        c = r["check"]
        return f"额外列表查询经{route}，使用另一条预热连接到同一服务线程。发出于 +{c['send']}，耗时 {c['elapsed']} 毫秒。"
    if action == "method":
        times = [round(r["seen"][k]["reply"] - r["seen"][k]["entry"], 3) for k in "ab"]
        return f"两笔原处理函数入口至发出回调分别为 {times[0]}、{times[1]} 毫秒。"
    if action == "outcome":
        return "两次调用均为 gRPC OK，返回的支持币种和换汇金额均通过校验。"
    require(action == "0")
    return "本次未追加证据。"


def materials(case, arm, r):
    require(arm in ARMS)
    options = menu(case)
    first, second = r["pair"]
    readings = f"主面板最大间隔 {r['lag']}。两次请求分别在 +{first['send']} 和 +{second['send']} 发出，列表查询耗时 {first['elapsed']}，换汇耗时 {second['elapsed']}。"
    choices = "\n".join(f"{k}  {_NAMES[v]}" for k, v in options.items())

    def render(*parts):
        return "\n\n".join(p for p in parts if p)

    return {
        "start": render(_START, readings, choices, _PLAN if arm == "guided" else "", _ASK, _FORMAT),
        "review": render(_VERDICT, _FINISH if arm == "guided" else "", _FORMAT),
        **{k: observation(r, v) for k, v in {"0": "0", **options}.items()},
    }


def prepare(folder):
    rows = cases()
    folder.mkdir(exist_ok=False)
    for key, (case, arm) in assignment().items():
        directory = folder / str(key)
        directory.mkdir()
        for name, s in materials(case, arm, rows[case]).items():
            (directory / f"{name}.txt").write_text(s, encoding="utf8", newline="\n")


def compatible(r, actions):
    """Prospective evidence standard. The histogram reset at onset cannot exclude a stall."""
    require(set(actions) <= set(ACTIONS) | {"0"})
    probe = [r["probe"], r["check"]["elapsed"]] if "check" in actions else [None, None]
    live = lab.possible(
        [x["elapsed"] for x in r["pair"]], *probe, r["early"] if "history" in actions else None
    )
    return "".join(sorted(TAGS[x] for x in live))


def decision(case, r, choices, answer):
    require(
        type(answer) is str
        and answer
        and set(answer) <= set(TAGS.values())
        and len(answer) == len(set(answer))
    )
    options = menu(case) | {"0": "0"}
    require(
        type(choices) is list
        and 1 <= len(choices) <= 2
        and all(type(c) is str and c in options for c in choices)
    )
    require(choices.count("0") + len(set(choices) - {"0"}) == len(choices))
    actual = "".join(sorted(answer))
    seen = compatible(r, [options[c] for c in choices])
    best = compatible(r, ACTIONS)
    require(best and TAGS[r["mode"]] in best and set(best) <= set(seen))
    return {
        "adequate": actual == seen,
        "resolved": actual == seen == best,
        "unsupported": not set(seen) <= set(actual),
        "missed": TAGS[r["mode"]] not in actual,
        "lucky": actual == best != seen,
        "reachable": best == seen,
        "queries": len(choices) - choices.count("0"),
    }


def project(data):
    require(
        type(data) is dict
        and set(data) == {"model", "effort", "runs"}
        and (data["model"], data["effort"]) == ("gpt-6.2-sol", "ultra")
    )
    rows = cases()
    remaining = assignment()
    require(type(data["runs"]) is list and len(data["runs"]) == len(remaining))
    scores = {}
    for d in data["runs"]:
        require(
            type(d) is dict
            and set(d) == {"id", "actions", "kept", "material"}
            and type(d["id"]) is int
            and d["id"] in remaining
        )
        case, arm = remaining.pop(d["id"])
        r = rows[case]
        require(d["material"] == digest(materials(case, arm, r)))
        require(all(type(d[k]) is list and len(d[k]) == 2 for k in ("actions", "kept")))
        scores[case, arm] = [decision(case, r, d["actions"][: j + 1], a) for j, a in enumerate(d["kept"])]
    require(not remaining)
    return scores


def _without_history(data, rows):
    """Sensitivity only. Ignore archive peaks when the base and end count are not visible."""
    deck = assignment()
    counts = {arm: {"exact": 0, "excluded": 0} for arm in ARMS}
    for d in data["runs"]:
        i, arm = deck[d["id"]]
        actions = [menu(i).get(c, "0") for c in d["actions"]]
        visible = set(compatible(rows[i], [a for a in actions if a != "history"]))
        answer = set(d["kept"][-1])
        counts[arm]["exact"] += answer == visible
        counts[arm]["excluded"] += not visible <= answer
    return counts


def summarize(data):
    from triage.sop_trial_gate import review

    scores = project(data)
    counts = {}
    for arm in ARMS:
        rounds = [scores[i, arm] for i in range(len(CASES))]
        counts[arm] = {
            phase: {k: sum(t[j][k] for t in rounds) for k in rounds[0][j]}
            for j, phase in enumerate(("first", "final"))
        }
        for name, a, b in (("gain", False, True), ("loss", True, False)):
            counts[arm][name] = sum(x["resolved"] == a and y["resolved"] == b for x, y in rounds)
    pairs = {str(i): tuple(scores[i, arm][1]["resolved"] for arm in ARMS) for i in range(len(CASES))}
    source = {"0": pairs.pop("0")}
    return {
        "scores": counts,
        "gate": review(source, pairs),
        "sensitivity_ignore_archive": _without_history(data, cases()),
    }


SAMPLE = Path(__file__).resolve().parents[2] / "tests/fixtures/currency_desk_trial.json"


if __name__ == "__main__":
    from triage.holmes_io import parse_object

    print(json.dumps(summarize(parse_object(SAMPLE.read_bytes())), sort_keys=True, indent=2))
