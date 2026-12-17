"""Final visibility of earlier cart gaps, independent of which strategy was taken.

Call only after the transcript, archive and all relevant receipts have
been checked. Local request identifiers are transient and never emitted.
"""

from __future__ import annotations

from collections import Counter

from triage import cart_gap_coach, cart_request_review, holmes_io, tool_coach


def _identity(params, text, line):
    raw = text.splitlines()[line - 1].removeprefix(params["pod_name"] + "/server: ")
    return params["pod_name"], holmes_io.parse_object(raw)["http.req.id"]


def _origin(pages, notes):
    """Deduplicate a target across source pages and decision points within one run."""
    targets = {}
    for note in notes:
        for locations in note["requests"]:
            for ref in locations:
                issued, line = ref["issued"], ref["completion_line"]
                args, _, text, _ = pages[issued]
                key = _identity(args, text, line)
                item = targets.setdefault(key, {"decision": note["decision"], "positions": []})
                item["positions"].append((issued, line, ref["visible_from"]))
    return targets


def _status(view, target):
    # A late conflict removes a previously retained origin. It cannot
    # be restored by a different request with a similar error string.
    refs = [view.get((n, line)) for n, line, _ in target["positions"]]
    first = refs[0]
    if first is None or not all(other is first for other in refs):
        return "withdrawn"
    if first["outcome"] == "unresolved_500":
        return "unpaired"
    pair = next(r for r in first["references"] if "rpc" in r)
    return "later" if pair["turn"] >= target["decision"] else "in_flight"


def _limits(limit, previous):
    if type(limit) is not int or any(type(cap) is not int for cap in previous):
        return "unknown"
    if limit < min(previous):
        return "lower"
    if limit > max(previous):
        return "higher"
    return "same" if previous == {limit} else "mixed"


def summarize(messages, numbers, notes):
    """Count distinct requested completions and distinct later calls, never their product."""
    arrivals = tool_coach._arrivals(messages, latest_only=False)
    pages = {}
    logs = {}
    for pos, req, reply in arrivals:
        if req["function"]["name"] != "fetch_pod_logs":
            continue
        issued = pos["issued"]
        logs[issued] = pos["turn"]
        if page := cart_request_review._page(req, reply):
            pages[issued] = page
    targets = _origin(pages, notes)
    view = {
        (ref["issued"], ref["completion_line"]): row
        for row in cart_request_review.review(messages)["requests"]
        for ref in row["references"]
    }
    outcomes = Counter()
    next_logs = Counter()
    same = {}
    for key, target in targets.items():
        outcomes[_status(view, target)] += 1
        reach = "none"
        for issued, turn in logs.items():
            # Do not credit an earlier parallel action for reacting to a later decision.
            if turn < target["decision"]:
                continue
            if reach == "none":
                reach = "other"
            if issued not in pages or pages[issued][0]["pod_name"] != key[0]:
                continue
            reach = "same_pod"
            record = same.setdefault(issued, {"origins": set(), "targets": 0})
            record["targets"] += 1
            record["origins"].update(
                (n, decision) for n, _, decision in target["positions"] if decision <= turn
            )
        next_logs[reach] += 1
    calls = []
    for issued, record in sorted(same.items()):
        args, _, _, counts = pages[issued]
        limits = {pages[n][0].get("limit") for n, _ in record["origins"]}
        calls.append(
            {
                "call": numbers[issued],
                "decisions": sorted({turn for _, turn in record["origins"]}),
                "targets": record["targets"],
                "shown": counts["shown"],
                "available": counts["available"],
                "bounded": all(args.get(k) is not None for k in ("start_time", "end_time")),
                "completion_terms": bool(cart_gap_coach._terms(args.get("filter"))),
                "limit": _limits(args.get("limit"), limits),
            }
        )
    return {
        "distinct": len(targets),
        "outcomes": {k: outcomes[k] for k in ("later", "in_flight", "unpaired", "withdrawn")},
        "next_logs": {k: next_logs[k] for k in ("same_pod", "other", "none")},
        "calls": calls,
    }


def markdown(result):
    if not result:
        return []
    outcomes, reach = result["outcomes"], result["next_logs"]
    lines = [
        "### 调查结束时还缺多少证据",
        "",
        (
            f"按本次轨迹去重后有 {result['distinct']} 笔。后来发出的查询里出现成对调用记录 {outcomes['later']} 笔，"
            f"较早发出但延迟返回的查询中出现 {outcomes['in_flight']} 笔。"
            f"最终未配对 {outcomes['unpaired']} 笔，原证据因冲突等原因撤回 {outcomes['withdrawn']} 笔。"
        ),
        "",
        (
            f"按每笔第一次可建议补查的轮次算，{reach['none']} 笔之后没有再发起 Pod 日志查询，"
            f"{reach['other']} 笔之后查过日志但没有可核验的同 Pod 页，{reach['same_pod']} 笔之后有同 Pod 页。"
        ),
        "",
    ]
    for item in result["calls"]:
        show = f"展示 {item['shown']}/{item['available']} 行"
        window = "指定起止时间" if item["bounded"] else "未固定完整时间窗"
        limit = {
            "lower": "行数上限更低",
            "higher": "行数上限更高",
            "same": "行数上限相同",
            "mixed": "上限相对多页有差异",
            "unknown": "上限不可比",
        }[item["limit"]]
        lines.append(f"- 调用 #{item['call']}，{show}，{window}，{limit}。")
    lines.extend(
        [
            "",
            "每个调用只列一次。这里只核对最终可见内容。同一 Pod 的后续查询可能另有目的，不能据此认定它针对某笔请求、判断未展示行的内容或把新增证据归功于提示。",
            "",
        ]
    )
    return lines
