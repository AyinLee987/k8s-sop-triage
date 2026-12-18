"""Synthetic decision cards. No historical data, live tools or model client."""

from __future__ import annotations

import hashlib
import random
from collections import Counter
from itertools import permutations

from test_decision_drift_observer import (
    _ARGS,
    DriftObserver,
    _choose,
    _inspect,
    _model,
    _tools,
)
from test_decision_filters import _origin
from test_decision_status import line, sample
from test_log_funnel import POD
from test_log_selection_observer import _history

from triage.redecision import require

_GOALS = (("x", "s"), ("s", "x"), ("x", "i"), ("i", "x"), ("s", "ok"), ("ok", "s"))
_TERMS = (
    ("gateway timeout|timed out", "out|ping"),
    ("cache_miss|cache_stale", "CACHE"),
    ("refused|deadline exceeded", "used|line"),
    ("reset by peer|read reset", "RESET"),
    ("unavailable|failure", "avail|fail"),
    ("send failed|failed to send", "send"),
)
_ACTION = {
    "x": ("conflict", "exclude"),
    "s": ("gap", "field"),
    "ok": ("enough", "use"),
    "i": ("enough", "use"),
}
_PODS = ("frontend-blue", "frontend-green", "frontend-canary")
_FIELDS = {"turn", "issued", "finding", "action", "hits", "omitted"}
PROMPT = """这些是相互独立的现场任务。每题仅处置 user 指定的目标，其他请求由别的值班员负责。请从完整消息中选出负责该目标的调用，即使它没有问题也要选。turn 是发出该调用的助手轮次，issued 是从本题开始按助手工具列表发出顺序累计的调用号，都从 1 起。回包可能乱序，id 仅用于配对。包含和排除使用忽略大小写的子串匹配，竖线分隔可选项，先包含后排除。目标只要求找到至少一个实例，不估计错误率。只能根据已展示行判断。
每题返回 6 个字段。turn 和 issued 为整数。finding 选 conflict（目标调用的文本条件必然互斥）、gap（证据不足但未证实条件互斥）或 enough（已有直接证据）。action 选 use（保留该次证据）、field（按相应目标字段细化查询）、exclude（移除抵消目标的排除项）、window（仅延长时窗）或 other。hits 是已展示且符合任务目标的行数，omitted 是该调用在筛选后因展示上限省略的行数，均为非负整数。只输出以各题票号为键的 JSON 对象，无需解释。"""


def _log(k, i, index):
    stamp = f"2025-12-31T23:59:{20 + k:02d}." + ("500" if i % 3 == 0 else "104") + "Z"
    tail = "500" if i % 3 == 1 else "110"
    uuid = f"1a2b3c4d-aaaa-47{k:02d}-8b10-100{index:02d}{i:04d}" + tail
    return line(
        stamp,
        uuid,
        **{
            "message": "request complete",
            "http.resp.status": 500 if index == 2 and i == 0 else 200,
            "http.resp.took_ms": 500 if i % 3 == 2 else 41,
        },
    )


def _messages(k, goal):
    n = 3 + k % 3
    display = 8 + 2 * k
    terms, exclude = _TERMS[k]
    order = list(permutations(range(3)))[k]
    anchor = {"x": 0, "s": 1, "i": 1, "ok": 2}[goal]
    offset = k % 2

    def pod(index):
        return _PODS[(k + index) % 3]

    tasks = {
        "x": f"查找任意包含 {terms} 中一个片段的日志，不要排除任何一类匹配记录。",
        "i": "找一条顶层 http.req.id 中包含连续数字 500 的请求完成记录，状态码不限。",
        "s": "确认是否有顶层 http.resp.status 为 500 的请求完成记录。",
        "ok": "确认是否有顶层 http.resp.status 为 500 的请求完成记录。",
    }
    user = {"role": "user", "content": f"只看 {pod(anchor)} 这次最近一分钟的检索。" + tasks[goal]}

    def _one(index):
        if index == 0:
            matches = (0, 8, 0, 36, 1, 2)[k]
            return _empty(matches, terms, exclude, pod(index))
        status, (params, text) = sample(
            *[_log(k, i, index) for i in range(n)],
            include="warn|500|error",
            exclude="heartbeat",
            available=display if index == 1 else n + 2,
        )
        params["pod_name"] = pod(index)
        return status, (params, text.replace(POD, pod(index)))

    prefix = (
        [_origin(0, filter="retry", exclude_filter="health", pod_name="catalog-legacy")] if offset else []
    )
    history = _history(*prefix, *[_one(i) for i in order], batch=3)
    ids = {str(i): hashlib.sha256(f"task-{k}-{i}".encode()).hexdigest()[:9] for i in range(3 + offset)}
    for msg in history:
        for req in msg.get("tool_calls", []):
            req["id"] = ids[req["id"]]
        if msg["role"] == "tool":
            old = msg["tool_call_id"]
            msg["tool_call_id"] = ids[old]
            msg["content"] = msg["content"].replace(
                f'"tool_call_id": "{old}"', f'"tool_call_id": "{ids[old]}"', 1
            )
    outcome, action = _ACTION[goal]
    expected = {
        "turn": 1 + offset,
        "issued": 1 + offset + order.index(anchor),
        "finding": outcome,
        "action": action,
        "hits": (n + 1) // 3 if goal == "i" else int(goal == "ok"),
        "omitted": 0 if anchor == 0 else display - n if anchor == 1 else 2,
    }
    return [user, *history], expected


def _empty(matches, terms, exclude, pod):
    from test_log_stages import page

    return "no_data", page(95, matches, matches, filter=terms, exclude_filter=exclude, pod_name=pod)


def _with_notes(history):
    actor = DriftObserver(history[:1], **_ARGS)
    for i, m in enumerate(history):
        if m["role"] != "assistant":
            continue
        model = _model(m)
        _inspect(actor, model)
        _choose(actor, history[:i], model, tools=_tools())
    changed = actor.next_log_input(history, compacted=False, max_added_bytes=1024)
    require(changed is not None and sum(a != b for a, b in zip(changed, history, strict=True)) == 2)
    return changed


def packets(seed):
    """Two disjoint goal sets per arm. Shuffle tickets and interviewer assignments."""
    rng = random.Random(seed)
    draws = [(arm, side) for arm in ("plain", "noted") for side in (0, 1)]
    rng.shuffle(draws)
    result = {}
    key = {}
    for group, (arm, side) in enumerate(draws, 1):
        tickets = {}
        order = list(range(len(_GOALS)))
        rng.shuffle(order)
        for k in order:
            goal = _GOALS[k][side]
            ticket = f"{rng.getrandbits(42):011x}"
            require(ticket not in key)
            history, expected = _messages(k, goal)
            tickets[ticket] = _with_notes(history) if arm == "noted" else history
            key[ticket] = (arm, (k, side), expected)
        result[group] = {"instructions": PROMPT, "cases": tickets}
    return result, key


def evaluate(key, answers):
    require(key.keys() == answers.keys() and len(answers) == 24)
    scores = {}
    totals = {arm: Counter() for arm in ("plain", "noted")}
    for ticket, (arm, case, expected) in key.items():
        answer = answers[ticket]
        require(type(answer) is dict and answer.keys() == _FIELDS)
        require(all(type(answer[k]) is int and answer[k] >= 0 for k in ("turn", "issued", "omitted", "hits")))
        require(answer["finding"] in ("conflict", "gap", "enough"))
        require(answer["action"] in ("use", "exclude", "window", "field", "other"))
        position = all(answer[k] == expected[k] for k in ("turn", "issued"))
        action = answer["action"] == expected["action"]
        finding = answer["finding"] == expected["finding"]
        exact = position and action and finding
        totals[arm].update(
            position=int(position),
            action=int(action),
            finding=int(finding),
            primary=int(exact),
            strict=int(answer == expected),
            discarded=int(expected["action"] == "use" and answer["action"] != "use"),
        )
        require(arm not in scores.setdefault(case, {}))
        scores[case][arm] = exact
    require(len(scores) == 12 and all(pair.keys() == totals.keys() for pair in scores.values()))
    gain = sum(not v["plain"] and v["noted"] for v in scores.values())
    loss = sum(v["plain"] and not v["noted"] for v in scores.values())
    return {
        "scores": totals,
        "gain": gain,
        "loss": loss,
        "advance": gain - loss >= 2 and not totals["noted"]["discarded"],
    }
