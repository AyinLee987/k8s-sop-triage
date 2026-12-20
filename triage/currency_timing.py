"""Audit two timestamp citations on a currency claim without identifying an RPC.

A frontend order and homepage can disprove overlap of *those two HTTP
requests*. Independent services supply time candidates, never request joins.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from itertools import pairwise, product

from triage.frontend_events import app_source
from triage.frontend_failures import visible_log_pages
from triage.holmes_io import parse_object
from triage.log_pages import reviewed_events, times_fit, validated_pages
from triage.log_time import NS, timestamp_ns
from triage.request_sample import completion
from triage.trajectory import object_services, parse_report, review

_MS = 10**6
_DAY = 86400 * NS
_FE, _CO, _FX = "frontend", "checkoutservice", "currencyservice"
_LIST = "Getting supported currencies..."
_CONVERT = "conversion request successful"
_CLOCK = r"((?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]\.[0-9]{3,9})"
_HOME = re.compile(
    rf"首页\s+([0-9a-f]{{8}})\s+{_CLOCK}\s*开始[，,]\s*currency 的 Getting supported currencies "
    rf"直到\s*{_CLOCK}\s*才出现\(\+([0-9]{{1,5}})ms\)[，,]\s*请求\s*{_CLOCK}\s*完成[。.]?"
)
_WAIT = re.compile(
    rf"currency 日志在\s*{_CLOCK}\s*(?:→|->)\s*{_CLOCK}\s*之间\s*([0-9]{{1,5}})ms\s*完全空白[，,]\s*"
    rf"同期 checkoutservice PlaceOrder\({_CLOCK}\)\s*(?:→|->)\s*payment\({_CLOCK}\)\s*"
    r"与 frontend 首页请求都在等待 currency(?:[，,]\s*恢复后\s*\.[0-9]{3}(?:/\.[0-9]{3})+\s*集中完成)?[。.]?"
)


def _near(value, clock):
    """Resolve printed UTC time of day to the nearest day across midnight."""
    printed = timestamp_ns("1970-01-01T" + clock + "Z")
    return value + (printed - value + _DAY // 2) % _DAY - _DAY // 2


def _fits(value, clock):
    # Allow truncation or rounding at the precision used by the author.
    return abs(value - _near(value, clock)) < 10 ** (9 - len(clock.split(".")[1]))


def _claim(record):
    return _citations(parse_report(record))


def _citations(report):
    found = []
    causes = (report or {}).get("root_causes", [])
    for i, item in enumerate(causes):
        if (
            item.get("role") != "primary"
            or item.get("mechanism") != "app"
            or object_services(item.get("object")) != [_FX]
        ):
            continue
        evidence = item.get("evidence")
        if not isinstance(evidence, list) or not all(isinstance(s, str) for s in evidence):
            continue
        for j, sentence in enumerate(evidence):
            for kind, pattern in (("home", _HOME), ("overlap", _WAIT)):
                if m := pattern.fullmatch(sentence.strip()):
                    found.append((i, j, kind, m.groups()))
    if len(found) != 2:
        return None
    (i, j, kind, home), (other, k, second, wait) = sorted(found, key=lambda row: row[2])
    if i == other and kind == "home" and second == "overlap":
        return i, j, k, home, wait, causes[i]["object"]
    return None


@dataclass(frozen=True, repr=False)
class _Line:
    number: int
    time: int
    msg: str
    data: dict


def _read(body, params, footer, service):
    """Keep line numbers in the displayed body. No hidden raw copies."""
    pod = params["pod_name"]
    rows = []
    if len(body) > 1_000_000:
        return []
    for n, line in enumerate(body.splitlines(), 1):
        line = line.removeprefix(f"{pod}/server: ")
        if service == _FE and line == "env platform is either empty or invalid":
            continue
        d = parse_object(line)
        msg = d.get("message")
        if (
            not isinstance(msg, str)
            or not app_source(d)
            or d.get("namespace", "boutique") != "boutique"
            or any(d.get(k, pod) != pod for k in ("pod", "pod_name", "hostname"))
            or d.get("level", d.get("severity")) != d.get("severity")
        ):
            return []
        if service == _FX:
            ms = d.get("time")
            if (
                type(ms) is not int
                or not 10**12 <= ms < 10**13
                or "timestamp" in d
                or d.get("hostname") != pod
                or d.get("name") != "currencyservice-server"
                or d.get("severity") != "info"
                or type(d.get("pid")) is not int
                or d["pid"] <= 0
                or msg not in (_LIST, _CONVERT)
            ):
                return []
            stamp = ms * _MS
        else:
            stamp = timestamp_ns(d.get("timestamp"))
            if stamp is None or "time" in d or d.get("severity") not in ("debug", "info"):
                return []
        if rows and stamp < rows[-1].time:
            return []
        rows.append(_Line(n, stamp, msg, d))
    if rows and times_fit(params, footer, rows[0].time, rows[-1].time, require_closed=False):
        return rows
    return []


def _frontend(rows):
    """Only whole, same-page successful requests with one stable identity."""
    by_id = defaultdict(list)
    for row in rows:
        rid = row.data.get("http.req.id")
        if isinstance(rid, str) and rid.strip() and rid == rid.strip():
            by_id[rid].append(row)
    for rid, group in by_id.items():
        session = group[0].data.get("session")
        if not isinstance(session, str) or not session or session.strip() != session:
            continue
        home = group[0].data.get("http.req.path") == "/"
        route = ("GET", "/") if home else ("POST", "/cart/checkout")
        if any(
            row.data.get("session") != session
            or (row.data.get("http.req.method"), row.data.get("http.req.path")) != route
            for row in group
        ):
            continue
        if home:
            group = [r for r in group if r.msg != "ENV_PLATFORM is: local"]
        expected = ("home",) if home else ("placing order", "order placed")
        if tuple(row.msg for row in group) != ("request started", *expected, "request complete"):
            continue
        last = group[-1].data
        duration = last.get("http.resp.took_ms")
        if (
            type(last.get("http.resp.status")) is int
            and last["http.resp.status"] == 200
            and type(duration) is int
            and 0 <= duration <= 60_000
            and (group[-1].time - group[0].time) // _MS == duration
        ):
            yield home, rid, session, group


def _checkout(rows, order, session, wait):
    selected = [row for row in rows if order[1].time < row.time < order[-2].time]
    if len(selected) != 3:
        return None
    first, paid, last = selected
    if (
        first.msg.startswith(f'[PlaceOrder] user_id="{session}" ')
        and paid.msg.startswith("payment went through (")
        and last.msg.startswith("order confirmation email sent to ")
        and first.time < paid.time < last.time
        and _fits(first.time, wait[3])
        and _fits(paid.time, wait[4])
    ):
        return selected
    return None


def _currency(rows, checkout, order, home, reported, wait):
    if len({r.data["pid"] for r in rows}) != 1:
        return None
    before = [r for r in rows if checkout[0].time < r.time < checkout[1].time]
    between = [r for r in rows if order[-2].time < r.time < order[-1].time and r.msg == _LIST]
    later = [r for r in rows if home[1].time <= r.time <= home[-1].time]
    # The reported clock falls in the cited HTTP interval. Compare existing
    # positive lines from the two windows, not the absence of unseen records.
    if (
        not home[0].time <= reported <= home[-1].time
        or len(between) != 1
        or len(later) < 3
        or later[0].msg != _LIST
        or any(r.msg != _CONVERT for r in later[1:])
        or abs(later[0].time - reported) < 100 * _MS
        or abs(later[-1].time - reported) > _MS
        or later[-1].time - later[-2].time < 180 * _MS
    ):
        return None
    pairs = [
        (a, b)
        for a, b in pairwise(before)
        if a.msg == b.msg == _CONVERT
        and _fits(a.time, wait[0])
        and _fits(b.time, wait[1])
        and b.time - a.time == int(wait[2]) * _MS
    ]
    if len(pairs) != 1:
        return None
    return (*pairs[0], between[0], later[0], later[-2], later[-1])


def _ms(interval):
    return round(interval / _MS, 6)


def _stable(facts, prefix, home, order):
    """Other pages may repeat the same events or point to a different request."""
    selected = {group[0].data["http.req.id"]: group for group in (home, order)}
    visits = {}
    spans = {}
    identities = {}
    session = order[0].data["session"]
    count = last = 0
    for ref, rows in facts[_FE]:
        for row in rows:
            req = row.data.get("http.req.id")
            if not isinstance(req, str):
                continue
            if req.startswith(prefix) and req != home[0].data["http.req.id"]:
                return False
            if req in selected:
                repeated = any(event.time == row.time and event.data == row.data for event in selected[req])
                if not repeated and row.msg != "ENV_PLATFORM is: local":
                    return False
            path = row.data.get("http.req.path")
            identity = (row.data.get("session"), row.data.get("http.req.method"), path)
            if identities.setdefault(req, identity) != identity:
                return False
            if path == "/cart/checkout" and req not in selected and identity[0] == session:
                # A second HTTP order can account for the same checkout events.
                # Do not select a candidate on the strength of its ending early.
                return False
            if path != "/" or identity[1] != "GET":
                continue
            low, high = spans.get(req, (row.time, row.time))
            low, high = spans[req] = min(low, row.time), max(high, row.time)
            if low <= order[-1].time and high >= order[0].time:
                return False
            if row.msg == "request complete":
                seen = completion(row.data)
                if (
                    not seen
                    or seen.ms > 60_000
                    or not seen.ms.is_integer()
                    or visits.setdefault(req, seen) != seen
                ):
                    return False
                if seen.end >= order[0].time and seen.end - (int(seen.ms) + 1) * _MS <= order[-1].time:
                    return False
                count += 1
                last = max(last, ref["visible_from"])
    return {"lines": count, "distinct": len(visits), "visible_by": last}


def _consistent(pages, source, start, end):
    """A second page may repeat events, never fill a gap used in the comparison."""
    by_time = defaultdict(list)
    for row in source:
        by_time[row.time].append(row.data)
    for _, rows in pages:
        if rows is source:
            continue
        for row in rows:
            if start <= row.time <= end and row.data not in by_time.get(row.time, ()):
                return False
    return True


def _results(facts, home_claim, wait):
    for frontend, rows in facts[_FE]:
        requests = list(_frontend(rows))
        homes = [(rid, group) for view, rid, _, group in requests if view and rid.startswith(home_claim[0])]
        if len(homes) != 1:
            continue
        _, home = homes[0]
        start = home[0].time
        reported = _near(start, home_claim[2])
        if (
            not _fits(start, home_claim[1])
            or not _fits(home[-1].time, home_claim[4])
            or abs(reported - start - int(home_claim[3]) * _MS) >= _MS
        ):
            continue
        for view, _, session, order in requests:
            if view or not 0 < start - order[-1].time < 60 * NS:
                continue
            cited = _near(order[1].time, wait[3])
            if not order[1].time - _MS < cited < order[-2].time + _MS:
                continue
            for (co, payments), (fx, events) in product(facts[_CO], facts[_FX]):
                checkout = _checkout(payments, order, session, wait)
                if not checkout or not (points := _currency(events, checkout, order, home, reported, wait)):
                    continue
                if not _consistent(facts[_CO], payments, order[1].time, order[-2].time):
                    continue
                if not _consistent(facts[_FX], events, checkout[0].time, home[-1].time):
                    continue
                if not (controls := _stable(facts, home_claim[0], home, order)):
                    continue
                a, b, after_order, listed, x, y = points
                yield {
                    "context_from": max(ref["visible_from"] for ref in (frontend, co, fx)),
                    "frontend": frontend,
                    "checked_homes": controls,
                    "checkout": co,
                    "currency": fx,
                    "order_lines": [r.number for r in order],
                    "home_lines": [r.number for r in home],
                    "checkout_lines": [r.number for r in checkout],
                    "order_gap_lines": [a.number, b.number],
                    "order_list_line": after_order.number,
                    "home_list_line": listed.number,
                    "home_gap_lines": [x.number, y.number],
                    "order_to_home_ms": _ms(start - order[-1].time),
                    "order_gap_ms": _ms(b.time - a.time),
                    "home_gap_ms": _ms(y.time - x.time),
                    "home_list_ms": _ms(listed.time - start),
                    "home_last_conversion_ms": _ms(y.time - start),
                    "claimed_list_ms": int(home_claim[3]),
                    "order_list_to_claim_ms": _ms(reported - after_order.time),
                    "order_to_payment_ms": _ms(checkout[1].time - checkout[0].time),
                }


def _currency_page(body):
    """Potential currency evidence, including escaped JSON spellings."""
    return "Getting supported" in body or _CONVERT in body or "\\u" in body


def inspect(raw, trace):
    """Keep this narrow counterexample local. It never replaces a reported cause."""
    if trace.get("state") not in ("review", "no_flags") or not (claim := _claim(raw)):
        return None
    i, j, k, home, wait, obj = claim
    if trace != review(raw):
        return None
    params = {}
    if not (events := reviewed_events(raw, trace, params)):
        return None
    facts = {_FE: [], _FX: [], _CO: []}
    # A conflicting positive citation, even on another page, precludes a note.
    needed = set()
    pods = {}
    for event, body, _ in visible_log_pages(raw, events, facts):
        if event["service"] != _FX or _currency_page(body):
            call, service = event["call"], event["service"]
            pod = params[call]["pod_name"]
            if pods.setdefault(service, pod) != pod:
                return None
            needed.add(call)
    pod = pods.get(_FX)
    if not pod or obj not in (_FX, pod, f"boutique/Pod/{pod}", f"boutique/pod/{pod}"):
        return None
    if not needed or len(needed) > 48:
        return None
    total = 0
    for event, body, footer, counts in validated_pages(raw, events, params, facts):
        call, service = event["call"], event["service"]
        if call not in needed:
            continue
        total += len(body)
        if total > 2_000_000:
            return None
        try:
            rows = _read(body, params[call], footer, service)
        except (ValueError, RecursionError):
            return None
        if not rows:
            return None
        if service == _FE and any(
            r.data.get("http.req.path") in ("/", "/cart/checkout")
            and (
                not r.data.get("http.req.id")
                or not isinstance(r.data.get("http.req.id"), str)
                or r.data["http.req.id"].strip() != r.data["http.req.id"]
            )
            for r in rows
        ):
            return None
        if service == _FX and any(r.msg == _LIST and _fits(r.time, home[2]) for r in rows):
            return None
        needed.remove(call)
        ref = {
            "call": call,
            "visible_from": event["visible_from"],
            "shown": counts[1],
            "omitted": counts[3],
        }
        facts[service].append((ref, rows))
    # Partial pages can veto a comparison. Require a single page for both
    # complete frontend sequences and one checkout and currency page each.
    candidates = sum(len(rows) >= 7 for _, rows in facts[_FE])
    if needed or candidates * len(facts[_CO]) * len(facts[_FX]) > 64:
        return None
    results = list(_results(facts, home, wait))
    if len(results) != 1:
        return None
    return {
        "claim": f"root_causes.{i}",
        "home_evidence": j,
        "overlap_evidence": k,
        "report_turn": trace["turns"],
        **results[0],
    }


def markdown(note):
    first, second = note["home_evidence"], note["overlap_evidence"]
    fe, co, fx = (note[k] for k in ("frontend", "checkout", "currency"))
    checked = note["checked_homes"]

    def cite(reference, lines):
        return f"#{reference['call']} 第 " + "、".join(map(str, lines)) + " 行"

    return "\n".join(
        [
            "## 首页与下单真的在同时等待吗",
            "",
            (
                f"第 {note['report_turn']} 轮报告的 {note['claim']}，请对照 evidence[{first}] 和 evidence[{second}]。"
                f"下列页面从第 {note['context_from']} 轮起均已可见。行号只数工具正文。"
            ),
            "",
            (
                f"**同一前端时钟。** {cite(fe, note['order_lines'])}记录下单，"
                f"{cite(fe, note['home_lines'])}记录报告举出的首页。两笔请求均能分别按完整请求号核对。"
                f"下单结束后 {note['order_to_home_ms']:.3f} 毫秒，这笔首页才开始。二者没有同时等待。"
            ),
            "",
            (
                f"另查全部可核实页面。截至第 {checked['visible_by']} 轮累计可见首页完成记录 {checked['lines']} 行，"
                f"按请求号去重有 {checked['distinct']} 笔。按完成时间和整毫秒耗时多放宽 1 毫秒回推，"
                "没有发现与这笔下单重叠的首页请求。"
            ),
            "",
            "**跨服务对照。** 以下按日志打印时间比较，未校准时钟。没有共同 RPC 编号，暂不把事件归属给具体请求。",
            "",
            (
                f"- {cite(co, note['checkout_lines'])}的下单入口与前端会话相符，至支付成功相隔约 "
                f"{note['order_to_payment_ms']:.3f} 毫秒。{cite(fx, note['order_gap_lines'])} "
                f"两条换汇成功日志相隔 {note['order_gap_ms']:g} 毫秒。"
            ),
            (
                f"- {cite(fx, [note['order_list_line']])}有支持币种查询，打印时间比报告所引时刻早 "
                f"{note['order_list_to_claim_ms']:g} 毫秒，落在订单生成到下单页结束之间。"
                "若运行逻辑与 v0.10.3 一致，下单成功页也会查支持币种。"
            ),
            (
                f"- {cite(fx, [note['home_list_line']])}已有支持币种查询，打印时间距首页开始约 "
                f"{note['home_list_ms']:.3f} 毫秒。{cite(fx, note['home_gap_lines'])}相隔 "
                f"{note['home_gap_ms']:g} 毫秒，后一行是换汇成功，距首页开始约 "
                f"{note['home_last_conversion_ms']:.3f} 毫秒。"
            ),
            "",
            (
                f"前端页显示 {fe['shown']} 行，省略 {fe['omitted']} 行。货币页显示 {fx['shown']} 行，"
                f"省略 {fx['omitted']} 行。筛选、截断和查询尚未覆盖的时间都可能留下空白。"
                "不能排除报告另指未展示的并发首页，也不能把日志空档认定为进程停顿或网络延迟。"
            ),
            "",
            (
                f"**建议改写**　举出的首页和下单分属两个时段。现有记录不足以核实支持币种查询等了 "
                f"{note['claimed_list_ms']} 毫秒，或两个客户端同时受阻。需按同一调用核对客户端发送、"
                "服务端接收、处理开始与回复时刻。"
            ),
            "",
        ]
    )
