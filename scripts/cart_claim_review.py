"""Local output for the opt-in pending answer checks in dispatch_review."""

from __future__ import annotations

from triage import (
    cart_claim,
    cart_rpc_review,
    decision_scope,
    dispatch_review,
    trajectory,
)


def _require(value):
    if not value:
        raise ValueError("invalid cart review")


def _coordinate(value):
    _require(
        type(value) is str and value.isascii() and value.isdecimal() and len(value) <= 9 and value[0] != "0"
    )
    return int(value)


def _select(messages, turn):
    _require(type(messages) is list and messages)
    if turn is not None:
        _require(type(turn) is int and turn > 0)
        n = 0
        for i, msg in enumerate(messages):
            if msg["role"] == "assistant":
                n += 1
                if n == turn:
                    messages = messages[: i + 1]
                    break
        else:
            raise ValueError("missing decision")
    _require(len(messages) >= 2 and messages[-2].get("role") == "tool")
    pending = messages[-1]
    if "token_count" in pending:
        _require(type(pending["token_count"]) is int and pending["token_count"] >= 0)
        pending = {k: v for k, v in pending.items() if k != "token_count"}
    _require(pending.get("role") == "assistant" and pending.get("tool_calls") in (None, []))
    dispatch_review._inventory([*messages[:-1], pending])
    return messages[:-1], pending


def collect(args, inputs):
    _require(not args.static_checks and not args.compare_replies)
    _require(not args.learn or (args.turn is None and args.cart_check is None))
    explicit = args.cart_check is not None
    scope = getattr(args, "answer_scope", False)
    _require(not scope or (not explicit and not args.cart_claim))
    if explicit:
        rpc, ordinal, *positions = args.cart_check
        _require(rpc in cart_rpc_review._CHECK and len(positions) >= 3)
        issued = _coordinate(ordinal)
        lines = [_coordinate(value) for value in positions]
        _require(len(set(lines)) == len(lines))
    reviews = []
    runs = readable = supported = 0
    for label, messages in inputs:
        prefix, pending = _select(messages, args.turn)
        runs += 1
        if explicit:
            note = cart_claim.check_call(prefix, issued=issued, completion_lines=lines, rpc=rpc)
            _require(note)
        else:
            try:
                if trajectory.parse_report({"result": pending.get("content")}) is None:
                    continue
                readable += 1
                if cart_claim._report(pending) is None:
                    continue
                supported += 1
            except (ValueError, RecursionError, OverflowError):
                continue
            note = decision_scope.review(prefix, pending) if scope else cart_claim.review(prefix, pending)
        if note:
            reviews.append({"run": label, **note} if label else note)
    _require(runs > 0)
    result = {
        "version": 1,
        "mode": "cart_check" if explicit else "answer_scope" if scope else "cart_claim",
        "runs": runs,
        "reviews": reviews,
    }
    if not explicit:
        result.update(readable=readable, supported=supported)
    return result


def render(data):
    parts = []
    if data["mode"] == "cart_claim":
        parts.extend(
            [
                "# 提交前核对购物车失败归因",
                "",
                (
                    f"检查了 {data['runs']} 份待答消息，{data['readable']} 份可读取结构化报告，"
                    f"{data['supported']} 份满足待答消息格式要求，{len(data['reviews'])} 份有数量相同的可见批次。"
                    "没有提示也可能是材料不足或不支持该写法。未更改答案和评分。"
                ),
            ]
        )
    if data["mode"] == "answer_scope":
        parts.extend(
            [
                "# 提交前核对主诉与次要根因",
                "",
                (
                    f"检查 {data['runs']} 份待答消息，读取到 {data['readable']} 份结构化报告，"
                    f"{data['supported']} 份满足格式要求，{len(data['reviews'])} 份需要核对延迟贡献。"
                    "这里列出原报告需要复核的位置，不修改原根因和评分。没有提示也可能是证据不够。"
                ),
            ]
        )
    for row in data["reviews"]:
        if parts:
            parts.append("")
        if "run" in row and data["mode"] != "answer_scope":
            parts.extend([row["run"], ""])
        if data["mode"] == "answer_scope":
            parts.append(decision_scope.markdown(row).rstrip())
            continue
        parts.append(cart_claim.markdown(row).rstrip())
        numbers = "、".join(str(n) for n in row["source"]["completion_lines"])
        parts.extend(["", f"对应完成记录在本页第 {numbers} 行。"])
    return "\n".join(parts).strip()
