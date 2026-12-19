"""Index fully specified subsecond clocks in final evidence against visible log lines.

A hit only means printed times are close. Neither causation nor an event's
identity can be recovered from proximity. Do not include free text, wall
times, identifiers or query parameters in the index.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal

from triage.boutique import SERVICES
from triage.frontend_events import app_source
from triage.holmes_io import evidence_history, parse_object
from triage.log_pages import (
    mixed_server_lines,
    reviewed_events,
    validated_pages,
    visible_times,
)
from triage.log_time import NS, timestamp_ns
from triage.trajectory import parse_report, review

_MS = 10**6
_DAY = 86400 * NS
_TIME = re.compile(
    r"(?<![0-9:.])(?:(?P<date>[0-9]{4}-[0-9]{2}-[0-9]{2})[T ])?"
    r"(?P<clock>(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]\.(?P<frac>[0-9]{3,9}))"
    # A compact or incomplete offset must never fall back to an unzoned UTC reading.
    r"(?P<zone>Z|[+-][0-9]{2}:[0-9]{2})?(?![0-9Zz]|[+-][0-9])"
)
# Values are fixed labels, never message fragments sourced from the recording.
_MARKS = {
    "frontend": (
        ("request started", "http_start"),
        ("request complete", "http_end"),
        ("request error", "http_error"),
        ("placing order", "placing"),
        ("order placed", "placed"),
        ("home", "home"),
    ),
    "paymentservice": (
        ("PaymentService#Charge invoked with request ", "charge"),
        ("Transaction processed: ", "processed"),
    ),
    "checkoutservice": (
        ("[PlaceOrder] user_id=", "place_order"),
        ("payment went through (", "paid"),
        ("order confirmation email sent to ", "sent"),
    ),
    "currencyservice": (
        ("Getting supported currencies...", "list_currencies"),
        ("conversion request successful", "converted"),
    ),
    "shippingservice": (
        ("[GetQuote] received request", "quote_start"),
        ("[GetQuote] completed request", "quote_end"),
        ("[ShipOrder] received request", "ship_start"),
        ("[ShipOrder] completed request", "ship_end"),
    ),
    "recommendationservice": (("[Recv ListRecommendations]", "recommended"),),
}


# Lookup hints only. A term may belong to another clause, an alternative
# explanation or a denial. Never turn a nearby name into an asserted event.
_TERMS = {
    "PlaceOrder": ("place_order",),
    "GetQuote": ("quote_start", "quote_end"),
    "ShipOrder": ("ship_start", "ship_end"),
    "Charge": ("charge",),
    "Transaction processed": ("processed",),
    "payment went through": ("paid",),
    "Getting supported currencies": ("list_currencies",),
    "conversion request successful": ("converted",),
    "ConvertCurrency": ("converted",),
    "ListRecommendations": ("recommended",),
}
_HINT = re.compile(
    r"(?<![a-z0-9_])(?:" + "|".join(map(re.escape, _TERMS)) + r")(?![a-z0-9_])", re.IGNORECASE | re.ASCII
)
_CANONICAL = {label.lower(): label for label in _TERMS}


@dataclass(frozen=True, repr=False)
class _Clock:
    value: int
    absolute: bool
    resolution: int
    hints: tuple[str, ...]

    def delta(self, printed):
        diff = printed - self.value
        return diff if self.absolute else (diff + _DAY // 2) % _DAY - _DAY // 2


def _clocks(text):
    previous = 0
    for match in _TIME.finditer(text):
        date = match["date"] or "1970-01-01"
        stamp = timestamp_ns(date + "T" + match["clock"] + (match["zone"] or "Z"))
        context = text[max(previous, match.start() - 64) : match.start()]
        hints = tuple(dict.fromkeys(_CANONICAL[token.lower()] for token in _HINT.findall(context)))
        if stamp is not None:
            yield _Clock(stamp, bool(match["date"]), 10 ** (9 - len(match["frac"])), hints)
        previous = match.end()


def _quotes(record):
    yield from _report_quotes(parse_report(record) or {})


def _report_quotes(report):
    for i, item in enumerate(report.get("root_causes", [])):
        rows = item.get("evidence")
        if not isinstance(rows, list):
            continue
        for j, sentence in enumerate(rows):
            if not isinstance(sentence, str):
                continue
            for n, clock in enumerate(_clocks(sentence), 1):
                yield i, j, n, clock


def _stamp(row, line):
    """Support RFC3339, integer Unix milliseconds, and decimal Unix seconds."""
    if ("timestamp" in row) == ("time" in row):
        return None
    if "time" in row:
        ms = row["time"]
        return ms * _MS if type(ms) is int and 10**12 <= ms < 10**13 else None
    value = row["timestamp"]
    if type(value) not in (float, int):
        return timestamp_ns(value)
    # The strict first pass already rejected duplicate keys and invalid numbers.
    seconds = json.loads(line, parse_float=Decimal)["timestamp"]
    if 0 < seconds < 2**32 and Decimal(seconds).as_tuple().exponent >= -9:
        return int(seconds * NS)
    return None


def _event(line, pod, service):
    try:
        row = parse_object(line)
        msg = row.get("message")
        if (
            not isinstance(msg, str)
            or not app_source(row)
            or row.get("namespace", "boutique") != "boutique"
            or any(row.get(k, pod) != pod for k in ("hostname", "pod", "pod_name"))
        ):
            return None
        stamp = _stamp(row, line)
    except (ArithmeticError, RecursionError, ValueError):
        return None
    if stamp is None:
        return None
    kind = "other"
    for marker, label in _MARKS.get(service, ()):
        variable = marker.endswith((" ", "=", "(", "]"))
        if msg == marker or (variable and msg.startswith(marker)):
            kind = label
            break
    return stamp, kind


def _pages(raw, events, params):
    for e, body, footer, counts in validated_pages(raw, events, params, SERVICES):
        prefix = params[e["call"]]["pod_name"] + "/server: "
        rows = [(i, line.removeprefix(prefix)) for i, line in enumerate(body.splitlines(), 1)]
        yield e, rows, footer, counts, False
    for e, rows, footer, counts in mixed_server_lines(raw, events, params, SERVICES):
        yield e, rows, footer, counts, True


def _issued(raw):
    """After reviewed_events has established a bijection, number ALL requests in assistant order."""
    requests = (
        req
        for msg in evidence_history(raw) or ()
        if isinstance(msg, dict)
        and msg.get("role") == "assistant"
        and isinstance(msg.get("tool_calls"), list)
        for req in msg["tool_calls"]
    )
    order = {req["id"]: i for i, req in enumerate(requests, 1)}
    return {i: order[entry["tool_call_id"]] for i, entry in enumerate(raw["tool_calls"], 1)}


def _index(raw, events, params, *, canonical=False):
    source = (
        (e, rows, footer, counts, multi, params[e["call"]])
        for e, rows, footer, counts, multi in _pages(raw, events, params)
    )
    return _index_pages(source, canonical=canonical)


def _index_pages(source, *, canonical=False):
    """Use the caller's numbering for all ties. Each source validates its own pages."""
    pages, single, mixed = [], {}, {}
    total = 0
    for e, rows, footer, counts, multiple, args in source:
        pod = args["pod_name"]
        seen = Counter()
        lines = []
        total += sum(len(line) for _, line in rows)
        if total > 8_000_000:
            return None
        for n, line in rows:
            parsed = _event(line, pod, e["service"])
            if not parsed:
                continue
            stamp, kind = parsed
            # Optional identity across re-renderings of the same JSON row.
            # Preserve exact parsed time even if a decimal timestamp is
            # rounded in the JSON library, plus multiplicity on one page.
            key = (stamp, json.dumps(parse_object(line), sort_keys=True)) if canonical else line
            seen[key] += 1
            lines.append((stamp, kind, n, (pod, key, seen[key])))
        if not lines:
            continue
        before = len(lines)
        allowed = visible_times(args, footer, (row[0] for row in lines))
        if not allowed:
            continue
        lines = [row for row in lines if row[0] in allowed]
        call = e["call"]
        pages.append(
            {
                "call": call,
                "visible_from": e["visible_from"],
                "service": e["service"],
                "multiple": multiple,
                "shown": counts[1],
                "omitted": counts[3],
                "indexed": len(lines),
                "outside": before - len(lines),
            }
        )
        pool = mixed if multiple else single
        for stamp, kind, n, key in lines:
            ref = {
                "call": call,
                "line": n,
                "visible_from": e["visible_from"],
                "service": e["service"],
                "kind": kind,
            }
            old = pool.get(key)
            if not old or (ref["visible_from"], call) < (old[1]["visible_from"], old[1]["call"]):
                pool[key] = stamp, ref
    return (
        sorted(pages, key=lambda p: p["call"]),
        list(single.values()),
        [value for key, value in mixed.items() if key not in single],
    )


def _order(ref):
    return abs(ref["delta_ns"]), ref["visible_from"], ref["call"], ref["line"]


def _compare(clock, rows, mixed):
    matches, near, shifted, several = [], [], [], []
    around = []
    for t, ref in rows:
        delta = clock.delta(t)
        if abs(delta) < 5 * clock.resolution:
            around.append((2 * abs(delta), ref["service"]))
        if abs(delta) < clock.resolution:
            matches.append({**ref, "delta_ns": delta})
        elif abs(delta) <= 3 * _MS:
            near.append({**ref, "delta_ns": delta})
        elif abs(delta) <= 60 * NS and delta % NS == 0:
            shifted.append({**ref, "delta_ns": delta})
    for t, ref in mixed:
        if abs(delta := clock.delta(t)) < clock.resolution:
            several.append({**ref, "delta_ns": delta})
    kinds = {kind for hint in clock.hints for kind in _TERMS[hint]}
    sensitivity = {}
    for twice, label in ((1, "0.5"), (2, "1"), (4, "2"), (10, "5")):
        services = [svc for distance, svc in around if distance < twice * clock.resolution]
        sensitivity[label] = {"lines": len(services), "services": len(set(services))}
    return {
        "sensitivity": sensitivity,
        "terms": list(clock.hints),
        "term_hits": sum(ref["kind"] in kinds for ref in matches),
        "count": len(matches),
        "service_count": len({ref["service"] for ref in matches}),
        "matches": sorted(matches, key=_order)[:12],
        "near_count": len(near),
        "near": sorted(near, key=_order)[:12],
        "mixed_count": len(several),
        "mixed": sorted(several, key=_order)[:12],
        "shifted": sorted(shifted, key=_order)[:4] if not matches else [],
    }


def inspect(raw, trace):
    """Local, read-only concordance. Never contributes edits to a blind packet."""
    if trace.get("state") not in ("review", "no_flags"):
        return None
    params = {}
    quotes = []
    for citation in _quotes(raw):
        if len(quotes) >= 128:
            return None
        quotes.append(citation)
    if not quotes or trace != review(raw):
        return None
    events = reviewed_events(raw, trace, params)
    if not events or not (table := _index(raw, events, params)):
        return None
    pages, rows, mixed = table
    if (len(rows) + len(mixed)) * len(quotes) > 2_000_000:
        return None
    # Preserve legacy archive ordering and deduplication. Annotate the
    # actual chosen witness, never the first request with the same arguments.
    issued = _issued(raw)
    for page in pages:
        page["issued"] = issued[page["call"]]
    for pool in (rows, mixed):
        for _, ref in pool:
            ref["issued"] = issued[ref["call"]]
    return {
        "report_turn": trace["turns"],
        "pages": pages,
        "citations": [
            {
                "claim": f"root_causes.{i}",
                "field": f"evidence.{j}",
                "ordinal": n,
                "precision_ns": clock.resolution,
                **_compare(clock, rows, mixed),
            }
            for i, j, n, clock in quotes
        ],
    }


_LABEL = {
    "http_start": "请求开始",
    "http_end": "请求结束",
    "http_error": "请求错误",
    "placing": "开始下单",
    "placed": "订单生成",
    "home": "首页",
    "charge": "支付入口",
    "processed": "交易处理完成",
    "place_order": "下单入口",
    "paid": "支付成功",
    "sent": "邮件已发",
    "list_currencies": "查询支持币种",
    "converted": "换汇成功",
    "quote_start": "报价开始",
    "quote_end": "报价完成",
    "ship_start": "发货开始",
    "ship_end": "发货完成",
    "recommended": "推荐列表",
    "other": "其他",
}


def _milliseconds(ns):
    return f"{ns / _MS:+.6f}".rstrip("0").rstrip(".") if ns else "0"


def _address(ref):
    sent = f"（发出 #{ref['issued']}）" if "issued" in ref else ""
    return f"归档 #{ref['call']}{sent}"


def _describe(rows, count):
    text = [
        f"{_address(r)} 第{r['line']}行（第{r['visible_from']}轮）{r['service']} "
        f"{_LABEL[r['kind']]} {_milliseconds(r['delta_ns'])}"
        for r in rows
    ]
    if count > len(rows):
        text.append(f"另有 {count - len(rows)} 行")
    return " · ".join(text) if text else "未找到"


def _where(row):
    return f"{row['claim']} / {row['field']} 第 {row['ordinal']} 处"


def _check(row):
    return not row["count"] or (bool(row["terms"]) and not row["term_hits"])


def _details(row):
    lines = []
    terms = "、".join(row["terms"])
    reason = "没有同精度候选" if not row["count"] else "同精度候选的事件类型都不同"
    if terms:
        reason = f"前文出现 {terms}，{reason}"
    lines.append(f"- **{_where(row)}**　{reason}。")
    if row["matches"]:
        lines.append("  - 时间相符的行　" + _describe(row["matches"], row["count"]))
    if row["mixed"]:
        lines.append("  - 多容器页明确标记为 server 的行　" + _describe(row["mixed"], row["mixed_count"]))
    if row["near"]:
        lines.append("  - 另查相距最多 3 毫秒的行　" + _describe(row["near"], row["near_count"]))
    if row["shifted"]:
        lines.append("  - 相差整秒，供排查抄录时对照　" + _describe(row["shifted"], len(row["shifted"])))
    return lines


def markdown(note):
    quotes = note["citations"]
    checks = [row for row in quotes if _check(row)]
    many = sum(row["count"] > 1 for row in quotes)
    missing = sum(row["count"] == 0 for row in quotes)
    lines = [
        "## 回查报告引用的时刻",
        "",
        (
            f"第 {note['report_turn']} 轮报告有 {len(quotes)} 处完整时刻。单容器页有 {len(quotes) - many - missing} 处对应一行，"
            f"{many} 处对应多行，{missing} 处没找到。用正文行号定位，时间差为日志减报告，单位毫秒。"
            "归档号按保存的工具清单计，发出号按助手请求顺序计，均从 1 开始。"
        ),
        "",
        (
            "匹配要求绝对差严格小于引用末位的一单位。未注明时区按 UTC，同一钟点可能出现在不同日期。"
            "前文出现的事件名只是查找线索。时间接近不能确认调用关系，漏采、筛选、精度或时钟差都可能影响对照。"
        ),
        "",
    ]
    if checks:
        lines.extend(["### 优先核对", ""])
        for row in checks:
            lines.extend(_details(row))
        lines.extend(["", "上述差异不能直接用来改写时刻或判分。", ""])
    lines.extend(
        [
            "### 单容器页逐项核对",
            "",
            "| 原报告位置 | 末位单位（毫秒） | 同精度候选 |",
            "| --- | ---: | --- |",
        ]
    )
    for r in quotes:
        lines.append(f"| {_where(r)} | {r['precision_ns'] / _MS:g} | {_describe(r['matches'], r['count'])} |")
    partial = [f"{_address(p)} 跳过 {p['outside']} 行" for p in note["pages"] if p["outside"]]
    if partial:
        lines.extend(["", "部分应用时刻落在可核对的查询范围之外。" + "，".join(partial) + "。"])
    return "\n".join([*lines, ""])


def batch(entries):
    """Present the small to-do list first. Keep the complete lookup with each individual report."""
    ordered = sorted(entries.items())
    citations = [c for _, (_, data) in ordered for c in data["citations"]]
    counts = Counter(min(2, c["count"]) for c in citations)
    cross = sum(c["service_count"] > 1 for c in citations)
    pending = sum(_check(c) for c in citations)
    lines = [
        (
            f"{len(entries)} 份报告中，共 {len(citations)} 处完整时刻可查。单容器页上 {counts[1]} 处对应一行，"
            f"{counts[2]} 处对应多行（其中 {cross} 处跨服务），{counts[0]} 处未找到。"
        ),
        "",
        (
            f"优先核对 **{pending} 处**。下文行号从工具正文首行数起，轮次指证据首次可见的轮次。"
            "正负数表示日志时刻减去引用时刻，单位毫秒。"
        ),
        "",
        (
            "差值的绝对值须小于引用末位的一单位。缺少时区时按 UTC 查找。"
            "前文的事件名只作提示，可能是在描述不同的调用。筛选、省略、精度和时钟偏差都会影响结果。"
        ),
        "",
    ]
    table = [
        "## 放宽时间差会怎样",
        "",
        "同一处引用放宽后，其他服务的日志也可能进入候选。下表只使用单容器页，逐次统计引用。",
        "",
        "| 允许差值小于末位单位的倍数 | 能查到 | 其中仅一行 | 其中多行 | 其中跨服务 |",
        "| ---: | ---: | ---: | ---: | ---: |",
    ]
    for factor in ("0.5", "1", "2", "5"):
        included = [row["sensitivity"][factor] for row in citations]
        one = sum(c["lines"] == 1 for c in included)
        many = sum(c["lines"] > 1 for c in included)
        several = sum(c["services"] > 1 for c in included)
        table.append(f"| {factor} | {one + many} | {one} | {many} | {several} |")
    table.extend(
        [
            "",
            "## 全部报告",
            "",
            "点击报告查看每一处引用。各行统计单位是引用次数，每处引用可能有多条日志候选。",
            "",
            "| 本地报告 | 仅一行 | 多行 | 未找到 | 优先核对 |",
            "| --- | ---: | ---: | ---: | ---: |",
        ]
    )
    for name, (ticket, note) in ordered:
        link = f"[{name}]({ticket}/review.md)"
        rows = note["citations"]
        checks = [c for c in rows if _check(c)]
        total = Counter(min(2, c["count"]) for c in rows)
        table.append(f"| {link} | {total[1]} | {total[2]} | {total[0]} | {len(checks)} |")
        if checks:
            lines.extend([f"## {link} · 第 {note['report_turn']} 轮报告", ""])
            for row in checks:
                lines.extend(_details(row))
            lines.append("")
    return "\n".join([*lines, *table, ""])
