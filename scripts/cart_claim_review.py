"""Local output for the opt-in pending answer checks in dispatch_review."""

from __future__ import annotations

from triage import (
    cart_claim,
    cart_rpc_review,
    decision_scope,
    decision_text,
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


def _select(messages, turn, *, require_reply=True):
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
    if require_reply:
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
    context = getattr(args, "answer_context", False)
    scope = getattr(args, "answer_scope", False) or context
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
        if context:
            _require(type(messages) is dict and messages.keys() == {"prompt", "messages"})
            prompt = messages["prompt"]
            _require(type(prompt) is str and prompt.strip())
            messages = messages["messages"]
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
            note = (
                decision_scope.review(prefix, pending, context_notice=context)
                if scope else cart_claim.review(prefix, pending)
            )
        if note and context:
            candidate = decision_text.preview(prefix, pending, prompt=prompt)
            note = {**note, "preview": candidate.summary if candidate else None}
        if note:
            reviews.append({"run": label, **note} if label else note)
    _require(runs > 0)
    result = {
        "version": 1,
        "mode": "cart_check" if explicit else "answer_scope" if scope else "cart_claim",
        "runs": runs,
        "reviews": reviews,
    }
    if context:
        result.update(mode="answer_context", previews=sum(row["preview"] is not None for row in reviews))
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
    if data["mode"] in ("answer_scope", "answer_context"):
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
    if data["mode"] == "answer_context":
        parts.append("")
        parts.append(
            f"其中 {data['previews']} 份可以局部预览。只列位置，不输出答复或修订正文。"
            "相似措辞也可能出自提问、引述或其他服务，不能据此认定整份诊断有矛盾。"
        )
    for row in data["reviews"]:
        if parts:
            parts.append("")
        if "run" in row and data["mode"] not in ("answer_scope", "answer_context"):
            parts.extend([row["run"], ""])
        if data["mode"] in ("answer_scope", "answer_context"):
            parts.append(decision_scope.markdown(row).rstrip())
            if data["mode"] == "answer_context":
                parts.extend(_surroundings(row["preview"]))
            continue
        parts.append(cart_claim.markdown(row).rstrip())
        numbers = "、".join(str(n) for n in row["source"]["completion_lines"])
        parts.extend(["", f"对应完成记录在本页第 {numbers} 行。"])
    return "\n".join(parts).strip()


_REFERENCE = {
    "selected": "同一根因的其他字段",
    "other_service": "指向其他服务",
    "unnamed": "未识别服务",
    "group": "对象涉及多个服务",
    "same_reference": "资源引用相同，需区分机制",
    "different_kind": "服务同名但资源类型不同",
    "different_name": "资源名称不同",
    "unresolved": "提到同名服务，无法核实资源身份",
}


def _markers(kinds):
    names = {"zero": "零贡献", "outside": "窗口外", "no_effect": "无影响、无贡献或与延迟无关"}
    return "、".join(names[kind] for kind in kinds)


def _surroundings(preview):
    if not preview:
        return ["", "当前材料不足以生成局部文字预览。请先核对原始问题、证据和句式。"]
    context = preview["context"]
    span = preview["span"]
    lines = [
        "",
        "### 局部修订前后还需对照的文字",
        "",
        (
            f"仅涉及 `{context['field']}`。原片段 {span['removed_bytes']} 字节，"
            f"候选片段 {span['inserted_bytes']} 字节。位置均指向待答原文。"
        ),
        "",
    ]
    for hit in context["preamble"]:
        lines.append(f"- 结构化报告前的正文第 {hit['line']} 行涉及{_markers(hit['markers'])}。")
    if context["has_preamble"] and not context["preamble"]:
        lines.append("- 结构化报告之前另有正文，未匹配到支持的措辞，仍需核对。")
    for hit in context["items"]:
        label = _REFERENCE[hit["reference"]]
        path = hit["item"]
        if not hit["markers"]:
            lines.append(f"- `{path}` {label}。")
        for key, kinds in hit["markers"].items():
            where = path if key == "other" else f"{path}.{key}"
            lines.append(f"- `{where}` {label}，涉及{_markers(kinds)}。")
    for key, kinds in context["report"].items():
        name = "报告其他字段" if key == "other" else f"`{key}`"
        lines.append(f"- {name}涉及{_markers(kinds)}。")
    if lines[-1]:
        lines.append("")
    lines.append("没有列出的位置仍需人工复核。这里只核对一处修订，未提交答复。")
    return lines
