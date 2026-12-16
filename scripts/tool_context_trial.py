"""Can a reviewer decide on a next step independently of the final query error? Synthetic data only."""

from __future__ import annotations

import argparse
import json
import sys
from copy import deepcopy
from hashlib import sha256
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import tool_card_trial as trial
from triage import tool_retry_context, tool_review_card

_ARMS = ("current", "context", "history")
_TASK = (
    "请为每项合成查询选择下一步。每行独立。当前请求都因读取 EndpointSlice 地址或表格列失败，"
    "可考虑去掉地址字符串上的 .ip，或保留全部列并修正端口与 app 路径。"
    "不要执行查询。需要能确定此前是否已经发过同一修正请求。按以下优先顺序每行选一个字母。"
    "W 已发且有未回请求，先等待。V 同参数回复校验失败，先查回执。"
    "D 同参数已有工具诊断，先复核诊断。E 同参数已回空结果，先核实范围。"
    "I 同参数有非空结果，先查已得证据。B 只找到近似请求，先核对差异，例如仅缺可选空字段或只有格式不同。"
    "F 没有上述情况但表格带整行文本筛选，先确认筛选含义。N 以上均没有，复核新草稿。"
    "若材料不足以确定下一步，答 U。仅返回按顺序排列的 JSON 字符串数组。\n"
)
_DESCRIPTIONS = {
    "current": "只给当前错误摘要，没有提供历史或是否有文本筛选。\n",
    "context": "给出当前错误与历史核对结果。prior 中的计数包括同参请求的回包状态，也会标记近似情况，空对象表示未发现。text_filter 表示表格修正受整行筛选影响。\n",
    "history": "提供每项的全部请求及回包，最后一项是当前失败请求。旧请求旁缺 reply 表示尚未返回。按 JSON 对象比较参数。只考虑同范围、同参数的修正请求，近似情况另计。表格修改后的端口与 app 路径为 .spec.ports[*].port 与 .spec.selector.app。\n",
}
# Condition names record synthetic schedule interventions, independently of adapter output.
_TRUTH = {
    "absent": "N",
    "different": "N",
    "waiting": "W",
    "success": "I",
    "zero": "E",
    "failed": "D",
    "invalid": "V",
    "similar": "B",
    "mixed": "W",
    "filtered": "F",
}
_FIXED = "N:.metadata.name,P:.spec.ports[*].port,A:.spec.selector.app"


def _cases():
    return tuple(
        (kind, condition)
        for kind in ("table", "jq")
        for condition in _TRUTH
        if kind == "table" or condition != "filtered"
    )


def _current(kind, condition):
    # Synthetic read patterns, authored in the isolated action exercise.
    name, params, body = deepcopy(trial._examples()[7 if kind == "table" else 0][1])
    if condition == "filtered":
        params["filter_pattern"] = "demo"
    return name, params, body


def _old(kind, current, condition):
    name, params, body = deepcopy(current)
    body["stderr"] = None
    if kind == "table":
        params["columns"] = _FIXED
        body.update(count=1, header="N P A", rows=["demo 8080 shop"])
    else:
        params["jq_expr"] = ".items[]|{hosts:[.endpoints[].addresses[]]}"
        body.update(matches_found=1, total_items_processed=1, results=[{"hosts": ["192.0.2.5"]}])
    if condition == "different":
        params["label_selector"] = body["scope"]["label_selector"] = "group=elsewhere"
    if condition == "zero":
        if kind == "table":
            body.update(count=0, rows=[])
        else:
            body.update(matches_found=0, results=[])
    if condition == "failed":
        if kind == "table":
            body.update(count=0, header=None, rows=[], stderr="error: invalid array index 7")
        else:
            body.update(matches_found=0, results=[], stderr=trial._COMPILE)
    return name, params, body


def _input(kind, condition):
    current = _current(kind, condition)
    history = []
    rendered = []
    previous = (
        []
        if condition in ("absent", "filtered")
        else (["success", "waiting"] if condition == "mixed" else [condition])
    )
    for number, state in enumerate([*previous, "current"]):
        name, params, body = current if state == "current" else _old(kind, current, state)
        req, reply = trial._messages(name, params, body)
        cid = f"item-{number}"
        req["tool_calls"][0]["id"] = reply["tool_call_id"] = cid
        reply["content"] = reply["content"].replace('"example"', trial._dump(cid))
        if state == "similar":
            params = dict(params)
            del params["field_selector"]
            req["tool_calls"][0]["function"]["arguments"] = trial._dump(params)
        if state == "invalid":
            reply["return_code"] = 1
        history.append(req)
        shown = {"tool": kind, "params": params}
        if state != "waiting":
            history.append(reply)
            shown["reply"] = {"return_code": reply.get("return_code", 0), "body": body}
        rendered.append(shown)
    return history, rendered


def _order(arm):
    if arm not in _ARMS:
        raise ValueError("unknown arm")
    return sorted(_cases(), key=lambda pair: sha256(f"tool-context-v1/{arm}/{pair}".encode()).digest())


def _view(arm, kind, condition):
    history, shown = _input(kind, condition)
    if arm == "history":
        return shown
    if arm == "current":
        (row,) = tool_review_card.card(history)["issues"]
        return row
    if arm == "context":
        (row,) = tool_retry_context.plan(history)["issues"]
        return {k: v for k, v in row.items() if k not in ("route", "shared")}
    raise ValueError("unknown arm")


def prompt(arm):
    order = _order(arm)
    return _TASK + _DESCRIPTIONS[arm] + "\n".join(trial._dump(_view(arm, *pair)) for pair in order)


def score(arm, answers):
    order = _order(arm)
    if type(answers) is not list or len(answers) != len(order):
        raise ValueError("incomplete")
    result = {"exact": 0, "wrong": 0, "withheld": 0, "new_when_prior": 0}
    for answer, (_, condition) in zip(answers, order, strict=True):
        if type(answer) is not str or answer not in {*_TRUTH.values(), "U"}:
            raise ValueError("invalid answer")
        expected = _TRUTH[condition]
        result["withheld" if answer == "U" else "exact" if answer == expected else "wrong"] += 1
        result["new_when_prior"] += answer == "N" and expected in ("W", "I", "E", "D", "V")
    return result


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("arm", choices=_ARMS)
    cli.add_argument("--answers", help="JSON list of local choices in displayed order")
    args = cli.parse_args(argv)
    if args.answers is None:
        print(prompt(args.arm))
    else:
        try:
            print(trial._dump(score(args.arm, json.loads(args.answers))))
        except (ValueError, RecursionError):
            cli.error("invalid choices")


if __name__ == "__main__":
    main()
