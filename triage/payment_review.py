"""Local sensitivity analysis of payment and checkout pages, with no RPC join."""

from __future__ import annotations

from itertools import product

from triage.frontend_events import app_source
from triage.holmes_io import parse_object
from triage.log_pages import reviewed_events, times_fit, validated_pages
from triage.log_time import timestamp_ns
from triage.payment_window import align, max_gap_range, offsets

_CO, _PAY = "checkoutservice", "paymentservice"
_MS = 10**6
_CAP = 1_500_000
_ORDER = (
    '[PlaceOrder] user_id="',
    "payment went through (transaction_id: ",
    'order confirmation email sent to "',
)
_BOOT = ("Tracing ", "Profiling ", "service config: ", "starting to listen on tcp: ")
_PAYMENT = ("PaymentService#Charge invoked with request ", "Transaction processed: ")


def _blocks(messages, service, omitted):
    if service == _CO:
        kinds = _ORDER
        if (
            all(msg.startswith(prefix) for msg, prefix in zip(messages[:4], _BOOT, strict=False))
            and len(messages) >= 4
        ):
            start = 4
        elif omitted and messages[0].startswith(_ORDER[1]):
            if len(messages) < 2 or not messages[1].startswith(_ORDER[2]):
                return None
            start = 2
        else:
            start = int(bool(omitted and messages[0].startswith(_ORDER[2])))
    else:
        kinds = _PAYMENT
        start = int(bool(omitted and messages[0].startswith(_PAYMENT[1])))
    width = len(kinds)
    if (len(messages) - start) % width or any(
        not msg.startswith(kinds[j % width]) for j, msg in enumerate(messages[start:])
    ):
        return None
    return list(range(start, len(messages), width))


def _page(event, body, args, footer, counts):
    """Unsupported interruptions, carry-over rows and non-serial calls veto the page."""
    if args.get("filter") or args.get("exclude_filter") or len(body) > 1_000_000:
        return None
    pod, service = args["pod_name"], event["service"]
    stamps, messages, pids = [], [], set()
    for line in body.splitlines():
        row = parse_object(line.removeprefix(f"{pod}/server: "))
        msg = row.get("message")
        if (
            not isinstance(msg, str)
            or not app_source(row)
            or row.get("severity") != "info"
            or row.get("level", "info") != "info"
            or row.get("namespace", "boutique") != "boutique"
            or any(row.get(k, pod) != pod for k in ("pod", "pod_name", "hostname"))
        ):
            return None
        if service == _PAY:
            pid, tick = row.get("pid"), row.get("time")
            if (
                type(pid) is not int
                or pid <= 0
                or type(tick) is not int
                or not 10**12 <= tick < 10**13
                or "timestamp" in row
                or row.get("hostname") != pod
                or row.get("name")
                != ("paymentservice-server" if msg.startswith(_PAYMENT[0]) else "paymentservice-charge")
            ):
                return None
            stamp = tick * _MS
            pids.add(pid)
        else:
            stamp = timestamp_ns(row.get("timestamp"))
            if stamp is None or "time" in row:
                return None
        stamps.append(stamp)
        messages.append(msg)
    if (
        not messages
        or stamps != sorted(stamps)
        or len(pids) > 1
        or not times_fit(args, footer, stamps[0], stamps[-1])
        or not (indexes := _blocks(messages, service, counts[3]))
    ):
        return None
    # More than one full entry is required for a comparison across orders.
    if len(indexes) < 2:
        return None
    ref = {
        "call": event["call"],
        "visible_from": event["visible_from"],
        "shown": counts[1],
        "omitted": counts[3],
        "available": counts[2],
        "blocks": len(indexes),
        "first_line": indexes[0] + 1,
    }
    return ref, [(stamps[i], stamps[i + 1]) for i in indexes]


def _range(data):
    return list(data) if data is not None else None


def _extremes(rows, skew):
    return {k: list(v) for k, v in max_gap_range(rows, skew=skew).items()}


def _compare(left, right):
    co, orders = left
    pay, charges = right
    result = align(orders, charges)
    data = {"checkout": co, "payment": pay, "visible_from": max(co["visible_from"], pay["visible_from"])}
    if not result:
        return {**data, "state": "decline"}
    data.update(peak=result["peak"], ties=result["ties"])
    if result["ties"] > 1:
        return {**data, "state": "tied"}
    lo, hi = result["interval"]
    data.update(offset_ns=[lo, hi], with_other_pair=result["with_other_pair"])
    # An offset chosen to maximize overlap of two otherwise unrelated pages
    # cannot by itself supply an attribution or a calibrated clock.
    if not lo <= 0 <= hi:
        return {**data, "state": "shifted"}
    if result["peak"] < 2:
        return {**data, "state": "sparse"}
    fixed, refs = [], []
    for a, b in result["pairs"]:
        start, paid = orders[a]
        invoked, processed = charges[b]
        fixed.append((start, invoked, processed, paid))
        refs.append(
            {
                "order_start": co["first_line"] + 3 * a,
                "charge": pay["first_line"] + 2 * b,
                "order_to_success_ns": paid - start,
                "from_invoked_ns": paid - invoked,
                "from_processed_ns": paid - processed,
            }
        )
    return {
        **data,
        "state": "compare",
        "pairs": refs,
        "cap_ns": _CAP,
        "cap_offset_ns": _range(offsets(fixed, limit=_CAP)),
        "invoked_over": sum(row["from_invoked_ns"] > _CAP for row in refs),
        "processed_over": sum(row["from_processed_ns"] > _CAP for row in refs),
        "maximum_ns": {
            "aligned": _extremes(fixed, 0),
            "within_one_ms": _extremes(fixed, _MS),
            "unrestricted": _extremes(fixed, None),
        },
    }


def inspect(record, trace):
    params = {}
    if not (events := reviewed_events(record, trace, params)):
        return None
    pages = {_CO: [], _PAY: []}
    for event, body, footer, counts in validated_pages(record, events, params, pages):
        try:
            table = _page(event, body, params[event["call"]], footer, counts)
        except (ValueError, RecursionError, ArithmeticError):
            continue
        if table:
            pages[event["service"]].append(table)
    if not 0 < len(pages[_CO]) * len(pages[_PAY]) <= 16:
        return None
    return {
        "report_turn": trace["turns"],
        "rpc_linked": False,
        "comparisons": [_compare(a, b) for a, b in product(pages[_CO], pages[_PAY])],
    }


def _ms(value):
    return f"{value / _MS:.6f}".rstrip("0").rstrip(".")


def _span(bounds):
    return f"{_ms(bounds[0])} 至 {_ms(bounds[1])}"


def _table(data):
    co, pay = data["checkout"], data["payment"]
    lines = [
        f"### 下单 #{co['call']} 和支付 #{pay['call']}",
        "",
        (
            f"第 {data['visible_from']} 轮已看到两页。下单 {co['shown']}/{co['available']} 行，"
            f"识别 {co['blocks']} 组。支付 {pay['shown']}/{pay['available']} 行，识别 {pay['blocks']} 组。"
            "分母是本页筛选后的行数。"
        ),
        "",
    ]
    if data["state"] == "decline":
        return [*lines, "存在歧义、缺少可行配对或超出计算预算，未比较。", ""]
    if data["state"] == "tied":
        return [*lines, f"最多对上 {data['peak']} 组，有 {data['ties']} 种同样多的配法，未选定。", ""]
    lines.extend(
        [
            (
                f"最多同时对上 {data['peak']} 组。换入至少一对不同的配对时，最多对上 {data['with_other_pair']} 组。"
                f"要保留全部 {data['peak']} 组，固定偏差需在 {_span(data['offset_ns'])} 毫秒之间。"
            ),
            "",
        ]
    )
    if data["state"] == "shifted":
        return [*lines, "只有移动时钟才能达到这个配对数。缺少独立校准，跳过延迟比较。", ""]
    if data["state"] == "sparse":
        return [*lines, "不足两组，跳过延迟比较。", ""]
    worst = max(data["pairs"], key=lambda pair: pair["from_processed_ns"])
    payment, order = worst["charge"], worst["order_start"]
    lines.extend(
        [
            (
                f"直接相减，支付入口到下单侧支付成功有 {data['invoked_over']} 组超过 1.5 毫秒，"
                f"从交易处理完成算起有 {data['processed_over']} 组超过。后者最大值 "
                f"{_ms(worst['from_processed_ns'])} 毫秒，见支付第 {payment}、{payment + 1} 行和"
                f"下单第 {order}、{order + 1} 行。"
            ),
            "",
            "固定这批候选配对，下表给出组内**最长间隔**的可行范围，单位毫秒。",
            "",
            "| 两侧时钟假设 | 支付入口到下单侧支付成功 | 交易处理完成到下单侧支付成功 |",
            "| --- | ---: | ---: |",
        ]
    )
    for label, key in (
        ("完全同步", "aligned"),
        ("偏差不超过 1 毫秒", "within_one_ms"),
        ("偏差未知", "unrestricted"),
    ):
        item = data["maximum_ns"][key]
        lines.append(f"| {label} | {_span(item['invoked'])} | {_span(item['processed'])} |")
    cap = data["cap_offset_ns"]
    lines.extend(
        [
            "",
            (
                f"要让这 {data['peak']} 组从支付入口算起都不超过 1.5 毫秒，"
                f"存在可行取整余数的偏差区间为 {_span(cap)} 毫秒。"
                if cap
                else "在固定配对和取整假设下，无法让每一组从支付入口算起都不超过 1.5 毫秒。"
            ),
            "",
        ]
    )
    return lines


def markdown(note):
    lines = [
        "## 能从支付日志确定回程耗时吗",
        "",
        (
            "只比较两条支付日志与下单服务记录支付成功的时点，间隔还包含服务内剩余工作。"
            "未确认共用交易号，配对仅供核实。不同页面可能重叠，结果不能相加。"
        ),
        "",
        (
            "假设下单日志时点准确，支付日志向下取整到毫秒，偏差为下单时钟减支付时钟，"
            "在同一组页面内固定。逐一检验能同时满足最多下单和支付记录的偏差。"
            "1.5 毫秒仅供对照，未作为告警门槛。"
        ),
        "",
    ]
    for data in note["comparisons"]:
        lines.extend(_table(data))
    lines.append(
        "**建议核对**　用同一 RPC 的客户端发送、支付处理开始与结束、客户端收到回复的记录再判断等待位置。"
        "仅凭时间接近，不能将全部等待归给请求方向或网络。"
    )
    return "\n".join([*lines, ""])
