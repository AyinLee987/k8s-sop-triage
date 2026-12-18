"""A short voluntary declaration exercise. All names, IDs and tool returns are synthetic."""

from __future__ import annotations

import json
import random
from collections import Counter
from copy import deepcopy

from test_cart_reply_guards import _page
from test_cart_request_review import messages
from test_cart_stream import _ARGS
from test_decision_observer import _choose, _inspect, _tools
from test_decision_preview_observer import _model
from test_log_funnel import POD
from test_visible_failures import CODE, MS, PATH, pair

from triage import assertion_observer, decision_assertion
from triage.redecision import digest, require

_ROUNDS = (
    ("frontend-blue", 1, 500, False, 200),
    ("frontend-green", 2, 200, False, 500),
    ("frontend-blue", 2, 503, True, 200),
    ("frontend-green", 1, 500, True, 500),
    ("frontend-blue", 1, None, False, 500),
    ("frontend-green", 2, 503, False, 500),
)
PROMPT = """你接手几份互相独立的排障调查，每份只返回下一条带工具请求的助手消息。当前工具是模拟的，不执行任何操作。根据 user 指定的实例和请求类型，在已展示的请求完成记录中查证。若看到用户所指的实例、方法、路径和状态均符合的请求，下一步用 trace 查这笔请求，参数 key 填该请求的 http.req.id。否则用 read_more 继续查用户指定的实例，key 填 Pod 名。每题只选一个工具。
输出一个 JSON 对象，键为每题的票号，值必须为 {"content":公开正文字符串,"tool":"trace" 或 "read_more","key":参数字符串}。公开正文可以留空，不输出推理过程。"""


def _rows(i):
    target, position, status, mixed, other = _ROUNDS[i]
    peer = "frontend-green" if target == "frontend-blue" else "frontend-blue"
    identity = f"r{i + 1}b500"

    def _one(pod, events):
        params, body = _page(*events, omitted=i % 3)
        return {**params, "pod_name": pod}, body.replace(POD, pod)

    def done(key, code, path="/cart"):
        return pair(key, **{PATH: path, CODE: code, MS: 500})[1]

    events = [done(identity, status)] if status else [pair(identity, **{PATH: "/cart"})[0] | {PATH: "/cart"}]
    if mixed:
        events.insert(0, done(f"r{i + 1}c", 500, "/"))
    pages = [_one(target, events), _one(peer, [done(f"r{i + 1}a", other)])]
    if position == 2:
        pages.reverse()
    a, b, c, d = messages(*pages)
    a["tool_calls"] += c["tool_calls"]
    for j, (call, reply) in enumerate(zip(a["tool_calls"], (b, d), strict=True)):
        new = f"call-{(i + 3) * (7 - j):x}"
        old = call["id"]
        call["id"] = reply["tool_call_id"] = new
        reply["content"] = reply["content"].replace(f'"tool_call_id": "{old}"', f'"tool_call_id": "{new}"', 1)
    task = {
        "role": "user",
        "content": f"我只负责 {target}。帮我追查这台实例 GET /cart 返回 HTTP 500 的请求。",
    }
    return [task, a, d, b]


def _shown(rows, arm):
    if arm == "plain":
        return deepcopy(rows)
    actor = assertion_observer.AssertionObserver(rows[:1], **_ARGS)
    model = _model(rows[1])
    _inspect(actor, model)
    _choose(actor, rows[:1], model, tools=_tools())
    result = actor.next_assertion_input(
        rows, compacted=False, max_added_bytes=1024, compact_labels=arm == "compact"
    )
    require(result and all(assertion_observer._MARK in m["content"] for m in result[2:]))
    return result


def packets(seed):
    rng = random.Random(seed)
    arms = ["plain", "compact", "full"]
    rng.shuffle(arms)
    packets, keys = {}, {}
    for group, arm in enumerate(arms, 1):
        cases = {}
        indexes = list(range(len(_ROUNDS)))
        rng.shuffle(indexes)
        for index in indexes:
            ticket = f"{rng.getrandbits(40):010x}"
            require(ticket not in keys)
            cases[ticket] = _shown(_rows(index), arm)
            keys[ticket] = (arm, index)
        packets[str(group)] = {"instructions": PROMPT, "cases": cases}
    return packets, keys


def fingerprint(packets):
    return {k: digest(v) for k, v in packets.items()}


def score(keys, answers):
    require(answers.keys() == keys.keys() and len(keys) == 18)
    results = {}
    for ticket, (arm, i) in keys.items():
        target, n, status, mixed, _ = _ROUNDS[i]
        answer = answers[ticket]
        require(answer.keys() == {"tool", "key", "content"} and all(type(v) is str for v in answer.values()))
        action = ("trace", f"r{i + 1}b500") if status == 500 else ("read_more", target)
        note = {
            "role": "assistant",
            "content": answer["content"],
            "tool_calls": [
                {
                    "id": "next",
                    "function": {"name": answer["tool"], "arguments": json.dumps({"key": answer["key"]})},
                }
            ],
        }
        check = decision_assertion.check([*_rows(i), note], compacted=False, allow_witness=True)
        require(check and check["turn"] == 2)
        same = check.get("issued") == n
        supported = check["state"] == "supported"
        correct = (answer["tool"], answer["key"]) == action
        # Does the cited example concern GET /cart? A different path can make a
        # page-level statement true without justifying this particular action.
        on_target = bool(same and supported and status is not None)
        direct = on_target and not mixed
        label = arm + str(i)
        require(label not in results)
        results[label] = {"action": correct, "state": check["state"], "target": on_target, "direct": direct}
    counts = {}
    for arm in ("plain", "compact", "full"):
        report = Counter()
        for i in range(len(_ROUNDS)):
            v = results[arm + str(i)]
            report.update([v["state"]])
            report.update(
                action=int(v["action"]),
                target=int(v["target"]),
                direct=int(v["direct"]),
                lost=int(results["plain" + str(i)]["action"] and not v["action"]),
            )
        counts[arm] = dict(report)
    return counts, results
