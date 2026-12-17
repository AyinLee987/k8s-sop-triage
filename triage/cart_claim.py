"""Read-only checks on a pending cart failure assertion. Never suppress a cause.

A report's count is a search hint only. A caller can separately verify one
explicit assertion about an exact set of source coordinates on a single page.
"""

from __future__ import annotations

import re

from triage import (
    cart_burst,
    cart_request_review,
    cart_rpc_review,
    claim_focus,
    claim_subject,
    dispatch_review,
    holmes_io,
    latency_claim,
    latency_context,
    trajectory,
)

_DIRECT = re.compile(
    r"(?:(?:仅|只)?(?:解释|说明)了?[ \t]*)?([1-9][0-9]{0,8})[ \t]*(?:个|笔|次)[ \t]*"
    r"GET[ \t]+/cart[ \t]+(?:返回[ \t]*)?(?:HTTP[ \t]*)?500"
)


def check_call(messages, *, issued, completion_lines, rpc):
    """Check 'every listed GET /cart failure received an error at this RPC'."""
    if (
        type(issued) is not int
        or issued < 1
        or type(rpc) is not str
        or rpc not in cart_rpc_review._CHECK
        or type(completion_lines) not in (tuple, list)
        or len(completion_lines) < 3
        or any(type(n) is not int or n < 1 for n in completion_lines)
        or len(set(completion_lines)) != len(completion_lines)
        or not (view := cart_burst.review(messages))
    ):
        return None
    lines = sorted(completion_lines)
    for item in view["bursts"]:
        if item["issued"] != issued or item["completion_lines"] != lines:
            continue
        same = other = 0
        for group in item["groups"]:
            if group["state"] == "caller":
                if group["rpc"] == rpc:
                    same += group["count"]
                else:
                    other += group["count"]
        unknown = len(lines) - same - other
        return {
            "version": 1,
            "state": "counterexample" if other else "incomplete" if unknown else "consistent",
            "rpc": rpc,
            "same": same,
            "other": other,
            "unknown": unknown,
            "source": item,
        }
    return None


def _count(item):
    text = item.get("explains")
    if (
        type(text) is not str
        or not 1 <= len(text) <= 280
        or item.get("role") not in ("primary", "secondary")
        or any(not c.isprintable() and c != "\t" for c in text)
        or item.get("confidence") not in (None, "high", "medium")
    ):
        return None
    end = latency_claim._END.search(text)
    prefix = text[: end.start()].strip() if end else text.strip().removesuffix("。")
    match = (
        _DIRECT.fullmatch(prefix)
        or latency_claim._CART.fullmatch(prefix)
        or latency_claim._TRAILING.fullmatch(prefix)
    )
    return int(match[1]) if match else None


def _pending_answer(pending):
    return not (
        type(pending) is not dict
        or pending.keys() - {"role", "content", "reasoning_content", "tool_calls", "provider_specific_fields"}
        or pending.get("role") != "assistant"
        or pending.get("tool_calls") not in (None, [])
        or pending.get("provider_specific_fields") not in (None, {"refusal": None})
        or type(pending.get("content")) is not str
        or (pending.get("reasoning_content") is not None and type(pending["reasoning_content"]) is not str)
        or not holmes_io._same_json(pending, pending)
    )


def _report(pending):
    if not _pending_answer(pending):
        return None
    # Protected output is only a count-based question about the final JSON.
    # Earlier prose may have qualifiers and never grants a rewrite.
    text = pending["content"]
    fence = holmes_io.json_fence(text.strip())
    if fence and fence.blocks != 1:
        return None
    return trajectory.parse_report({"result": text})


def review(messages, pending):
    """Compare one explicit count to a possible source. No server or membership inference."""
    try:
        report = _report(pending)
        if not report or not (seen := cart_burst.review(messages)):
            return None
        hits = [(i, item, count) for i, item in enumerate(report["root_causes"]) if (count := _count(item))]
        if len(hits) != 1:
            return None
        index, item, count = hits[0]
        sources = [b for b in seen["bursts"] if b["count"] == count]
        names = trajectory.services(item["object"])
        if (
            len(sources) != 1
            or len(names) != 1
            or names[0] not in claim_focus._NAMES["GET", "/cart"]
            or claim_subject.resolution(item["object"], set()) not in ("literal", "qualified")
            or claim_focus._conflict(report, index, names[0])
            or latency_context.ambiguous({k: v for k, v in item.items() if k != "explains"}, "GET", "/cart")
        ):
            return None
        turn, _ = dispatch_review._inventory([*messages, pending])
        return {
            "version": 1,
            "state": "count_only",
            "field": f"root_causes.{index}.explains",
            "reported_service": names[0],
            "report_turn": turn,
            "source": sources[0],
        }
    except cart_request_review._INVALID:
        return None


def markdown(note):
    if not note:
        return ""
    source = note["source"]
    lines = ["## 这批购物车失败能定位到哪次调用", ""]
    if note["state"] == "count_only":
        lines.append(
            f"第 {note['report_turn']} 轮的 `{note['field']}` 提到购物车失败，所在根因项列出 {note['reported_service']}。"
            "下方日志与草稿所写的失败数量相同。还需核对请求身份和时间，不能据此认定是同一批。"
        )
    else:
        status = {
            "consistent": "指定的完成行均有同一调用的错误记录。",
            "incomplete": "未能为每一笔找到可识别的配对错误，无法验证全部请求。",
            "counterexample": "至少一笔在另一处调用收到错误，不能将全部失败归到同一个调用点。",
        }[note["state"]]
        lines.append(f"检查每笔是否都在调用 {note['rpc']} 时收到错误。" + status)
    omitted = f"，另有 {source['omitted']} 行未展示" if source["omitted"] else ""
    lines.extend(
        [
            "",
            (
                f"按发出顺序，第 {source['issued']} 次工具请求从第 {source['visible_from']} 轮可见。"
                f"本页显示 {source['shown']} 行{omitted}。"
                f"所选 {source['count']} 笔 GET /cart 返回 500。"
            ),
            "",
        ]
    )
    lines.extend("- " + cart_rpc_review.description(g) for g in source["groups"])
    lines.extend(
        ["", "按 Online Boutique v0.10.3 前端核对。调用点不能证明实际出错的服务，也不能直接解释慢下单。"]
    )
    return "\n".join(lines) + "\n"
