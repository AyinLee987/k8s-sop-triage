"""Render only request references and relative times from the reviewed frontend pages."""

from __future__ import annotations


def _ref(location):
    return f"#{location['call']} 第 {location['line']} 行"


def _ms(ns):
    whole, frac = divmod(ns, 10**6)
    return f"{whole}.{frac:06d}"


def _entry(pair):
    if pair["basis"] == "inferred":
        low, high = map(_ms, pair["start_bounds_ns"])
        return f"仅推算开始 ({low}, {high}]"
    marker = "started" if pair["basis"] == "started" else "placing"
    label = "开始" if marker == "started" else "发起下单"
    action = f"{label} {_ms(pair['gap_ns'])}，{_ref(pair[marker])}"
    if "placed" in pair:
        action += f"。记录下单成功 {_ms(pair['placed_gap_ns'])}，{_ref(pair['placed'])}"
    return action


def markdown(note):
    pairs = note["pairs"]
    lines = [
        "## 购物车页报错后，同一会话还下单了吗",
        "",
        (
            f"可见的 GET /cart 失败按请求去重后有 {note['cart_failures']} 笔，"
            f"涉及 {note['cart_sessions']} 个会话，合并重复完成行 {note['duplicate_cart_lines']} 行。第 {note['report_turn']} 轮提交报告。"
        ),
        "",
        (
            f"以同一前端实例的购物车失败完成时刻为起点，查找随后 {note['window_ms']} 毫秒内"
            "开始的 POST /cart/checkout。只列双方都只有一个时间候选的同会话请求。"
            f"有开始或发起下单记录的 {note['direct']} 对，仅能推算开始时间的 {note['inferred']} 对。"
            f"排除其他会话 {note['different_session_pairs']} 对，边界不确定或有多个候选的 {note['ambiguous_pairs']} 对。"
        ),
        "",
    ]
    if pairs:
        lines.extend(
            [
                "| 购物车失败 | 下单动作与相对时间（毫秒） | 下单完成与相对时间（毫秒） | 证据齐备轮次 |",
                "|---|---|---|---:|",
            ]
        )
        for p in pairs:
            lines.append(
                f"| HTTP {p['cart_status']}，{_ref(p['cart'])} | {_entry(p)} | "
                f"HTTP {p['status']}，{_ms(p['complete_gap_ns'])}，{_ref(p['checkout'])} | {p['visible_from']} |"
            )
        lines.append("")
        if any(p["basis"] != "started" for p in pairs):
            lines.extend(
                [
                    (
                        "缺少请求开始行时，假设耗时向下取整到毫秒、写日志延迟可忽略，按完成时间回推开始区间。"
                        "发起下单的日志能直接证明处理已到这一步，但它可能晚于请求开始。"
                    ),
                    "",
                ]
            )
        if any(200 <= p["status"] < 300 for p in pairs):
            lines.extend(
                [
                    (
                        "**结论范围**　同一会话的购物车读取报错后，前端记录了下单成功响应。"
                        "这两笔请求可能属于不同操作。仅凭返回码，无法确认新商品是否加购成功、实际订单包含什么或是否正确扣款。"
                    ),
                    "",
                ]
            )
        else:
            lines.extend(
                [
                    "**结论范围**　同一会话内出现了下单尝试。即使下单报错，也要查订单和支付回执才能判断是否生效。",
                    "",
                ]
            )
        lines.append(
            "**优先补查**　按同一操作标识核对加购 POST 和重定向 GET，分别查加购写入结果、结账读取的商品和订单明细。"
            "若没有共同标识，保留关联待核实。不要自动重试加购或下单。"
        )
    else:
        lines.append("没有满足条件的可见请求对。页面可能经过筛选或截断，不能断定所有会话都放弃了下单。")
    lines.extend(
        [
            "",
            "页面截断、时长取整与日志延迟都可能遗漏候选。这里只能核实可见范围内的先后关系，未判断是否属于同一故障窗口，也未推断根因。",
            "",
        ]
    )
    return "\n".join(lines)
