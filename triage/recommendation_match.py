"""Local counterexamples to reading outbound recommendations as input identifiers.

Pair only two visible pages at a time. Never assume clocks are synchronized, that
a page is complete or that a feasible matching identifies any particular RPC.
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from decimal import Decimal

from triage.frontend_events import BOUTIQUE_POD_FIELDS, app_source
from triage.frontend_failures import _ns
from triage.holmes_io import json_fence, parse_object

_PRODUCT = re.compile(r"/product/([A-Z0-9]{10})")
_LIST = re.compile(r"\[Recv ListRecommendations\] product_ids=\[('[A-Z0-9]{10}'(?:, '[A-Z0-9]{10}'){0,4})?\]")
_CLAIM = re.compile(
    r"(?:商品页|商品详情页)\s*(?:基本|几乎)?不调(?:用)?\s*(?:recommendation(?:service)?|推荐服务)[。.]?$",
    re.IGNORECASE,
)
_MS = 1_000_000


def page_body(body, pod, service, *, timing=False, allow_prefix=False):
    """A contradictory source on even one row disqualifies the whole page."""
    lines = []
    if len(body) > 1_000_000:
        return ""
    for line in body.splitlines():
        if allow_prefix:
            line = line.removeprefix(f"{pod}/server: ")
        if not line.strip() or (service == "frontend" and line == "env platform is either empty or invalid"):
            continue
        row = parse_object(line)
        if (
            not app_source(row)
            or row.get("namespace", "boutique") != "boutique"
            or row.get("app", service) != service
            or any(row.get(key, pod) != pod for key in BOUTIQUE_POD_FIELDS)
            or (timing and (row.get("message") == "request error" or "time" in row))
        ):
            return ""
        lines.append(line)
    return "\n".join(lines)


def claim_line(text):
    """Only an explicit inference in the final reply, outside the structured report."""
    if not isinstance(text, str) or len(text) > 131072:
        return None
    try:
        block = json_fence(text)
    except ValueError:
        return None
    if not block or block.blocks != 1 or text[block.end :].strip():
        return None
    found = []
    for number, line in enumerate(text[: block.body_start].splitlines(), 1):
        if (
            re.search(r"(?:单(?:个)?\s*id|单个编号)", line, re.IGNORECASE)
            and re.search(r"→|所以|因此|故而", line)
            and _CLAIM.search(line)
            and not re.search(
                r"如果|假设|可能|举例|示例|误以为|不能|无法|撤回|否认|错误|不代表|并非|[?？“”「」]", line
            )
        ):
            found.append(number)
    return found[0] if len(found) == 1 else None


def _front(body, *, include_other=False):
    """Within one frontend page join start, handler entry and successful completion by identity."""
    groups = defaultdict(dict)
    identities = {}
    for line in body.splitlines():
        if not line.strip() or line == "env platform is either empty or invalid":
            continue
        row = parse_object(line)
        req = row.get("http.req.id")
        path = row.get("http.req.path")
        session = row.get("session")
        method = row.get("http.req.method")
        if isinstance(req, str) and req.strip():
            key = session, method, path
            if identities.setdefault(req, key) != key:
                return []
        if method == "GET" and isinstance(path, str) and (match := _PRODUCT.fullmatch(path)):
            marker = "serving product page"
        elif include_other and (method, path) == ("GET", "/cart"):
            marker = "view user cart"
        elif include_other and (method, path) == ("POST", "/cart/checkout"):
            marker = "order placed"
        else:
            continue
        if not all(isinstance(v, str) and v and v == v.strip() for v in (session, req)):
            return []
        kind = row.get("message")
        if kind not in ("request started", marker, "request complete"):
            continue
        if kind == "serving product page" and row.get("id") != match[1]:
            return []
        stamp = _ns(row.get("timestamp"))
        if stamp is None or kind in groups[req]:
            return []
        groups[req][kind] = stamp, row
    requests = []
    for entries in groups.values():
        if len(entries) < 3:
            continue
        start = entries["request started"][0]
        marker = next(k for k in entries if k not in ("request started", "request complete"))
        entry, handler = entries[marker]
        end, response = entries["request complete"]
        if response.get("http.resp.status") != 200 or type(response["http.resp.status"]) is not int:
            continue
        ms = response.get("http.resp.took_ms")
        if type(ms) is not int or not (0 <= ms <= 60000 and start <= entry <= end):
            return []
        if not ms * _MS <= end - start < (ms + 1) * _MS:
            return []
        # Route labels cannot collide with strictly ten-character product IDs.
        target = handler["id"] if marker == "serving product page" else marker
        requests.append((start, entry, end, target))
    return sorted(requests)


def identifiers(row):
    if row.get("name") != "recommendationservice-server" or not isinstance(row.get("message"), str):
        return None
    match = _LIST.fullmatch(row["message"])
    if not match:
        return None
    values = [v[1:-1] for v in match[1].split(", ")] if match[1] else []
    if len(set(values)) != len(values):
        return None
    return tuple(values)


def _recommend(body):
    rows = []
    for line in body.splitlines():
        if not line.strip():
            continue
        row = parse_object(line)
        values = identifiers(row)
        if values is None or type(row.get("timestamp")) not in (int, float):
            return []
        # Read the printed decimal seconds directly. A binary float loses
        # differences between closely spaced records at epoch-scale values.
        stamp = json.loads(line, parse_float=Decimal)["timestamp"]
        if not 0 < stamp < 2**32 or Decimal(stamp).as_tuple().exponent < -9:
            return []
        rows.append((int(stamp * 10**9), values))
    if len(rows) != len(set(rows)) or rows != sorted(rows, key=lambda r: r[0]):
        return []
    return rows


def _maximum(choices):
    """Number of requests that can receive distinct compatible observations."""
    owner = {}

    def assign(i, seen):
        for j in choices[i]:
            if j in seen:
                continue
            seen.add(j)
            if j not in owner or assign(owner[j], seen):
                owner[j] = i
                return True
        return False

    return sum(assign(i, set()) for i in range(len(choices)))


def _count(choices):
    """Count complete matchings. Forget used rows no future request can select."""
    future = [0] * (len(choices) + 1)
    for i in reversed(range(len(choices))):
        future[i] = future[i + 1] | sum(1 << j for j in choices[i])
    states = {0: 1}
    remaining = 100_000
    for i, eligible in enumerate(choices):
        remaining -= len(states) * len(eligible)
        if remaining < 0:
            return None
        updated = Counter()
        for occupied, n in states.items():
            for item in eligible:
                bit = 1 << item
                if not (occupied & bit):
                    updated[(occupied | bit) & future[i + 1]] += n
        states = updated
    return sum(states.values())


def compare(front, rec, shift_ms):
    """A bound on feasible associations, conditional on the chosen relative clock offset."""
    shifted = [(t + shift_ms * _MS, values) for t, values in rec]
    group = [
        (entry, end, sku)
        for start, entry, end, sku in front
        if shifted and shifted[0][0] <= start and end <= shifted[-1][0]
    ]
    compatible = [
        [j for j, (t, values) in enumerate(shifted) if entry <= t <= end and sku not in values]
        for entry, end, sku in group
    ]
    direct = [
        [j for j, (t, values) in enumerate(shifted) if entry <= t <= end and values == (sku,)]
        for entry, end, sku in group
    ]
    possible = _maximum(compatible)
    return {
        "shift_ms": shift_ms,
        "interior": len(group),
        "as_input_max": _maximum(direct),
        "as_output_max": possible,
        "complete_assignments": _count(compatible) if possible and possible == len(group) else 0,
    }


def _joint(rows, rec, shift_ms):
    """Stronger constraint: successful cart and order pages also consume one distinct row.

    Enforce intervals for every page. Exact cart contents are unknown. For
    checkout use only rows of five if this page demonstrates at least five
    distinct products, conditional on a stationary catalog.
    """
    shifted = [(t + shift_ms * _MS, values) for t, values in rec]
    catalog_min = len({sku for _, items in rec for sku in items})
    group = [
        (entry, end, target)
        for start, entry, end, target in rows
        if shifted[0][0] <= start and end <= shifted[-1][0]
    ]
    choices = [
        [
            i
            for i, (time, ids) in enumerate(shifted)
            if entry <= time <= end
            and target not in ids
            and (target != "order placed" or len(ids) >= min(catalog_min, 5))
        ]
        for entry, end, target in group
    ]
    counts = Counter(target for _, _, target in group)
    return {
        "cart": counts["view user cart"],
        "order": counts["order placed"],
        "complete_assignments": _count(choices) if group else 0,
    }


def counterexample(front, rec):
    """Find a witness for all in-range product requests without exporting their identities."""
    if len(front) > 96 or len(rec) > 256 or len(rec) < 2 or not front:
        return None
    products = [row for row in front if row[-1] not in ("view user cart", "order placed")]
    views = [compare(products, rec, shift) for shift in (0, -100, 100)]
    main = views[0]
    if main["interior"] < 2 or main["as_input_max"] or not main["complete_assignments"]:
        return None
    return {
        "complete_http": len(products),
        "lists_seen": len(rec),
        "singletons": sum(len(values) == 1 for _, values in rec),
        "views": views,
        "joint": [_joint(front, rec, v["shift_ms"]) for v in views] if len(front) > len(products) else [],
    }


def note(pages, line, related, turns, version, version_hint):
    """Earliest pair of pages giving a counterexample, with neither latest-page nor label selection."""
    lists, http = [], []
    for event, body in pages:
        ref = {"call": event["call"], "visible_from": event["visible_from"]}
        if len(body) > 1_000_000 or ref["visible_from"] > turns:
            continue
        try:
            if event["service"] == "frontend":
                records = _front(body, include_other=True)
                if records:
                    http.append((ref, records))
            else:
                rows = _recommend(body)
                if rows:
                    lists.append((ref, rows))
        except (ValueError, RecursionError, ArithmeticError):
            continue
    if len(lists) * len(http) > 128:
        return None
    pairs = sorted(
        (
            max(version["visible_from"], fe["visible_from"], rec["visible_from"]),
            fe["call"],
            rec["call"],
            fe,
            rec,
            orders,
            rows,
        )
        for fe, orders in http
        for rec, rows in lists
    )
    for visible, _, _, fe, rec, orders, rows in pairs:
        result = counterexample(orders, rows)
        if result is None:
            continue
        return {
            "kind": "product_route",
            "version_hint": version_hint,
            "image_table": version,
            "frontend": fe,
            "recommendation": rec,
            "context_from": visible,
            "claim_turn": turns,
            "line": line,
            "review_related": related,
            "correction": (
                f"若镜像与 {version_hint} 源码一致，商品页用当前商品编号查询推荐。日志中的 product_ids 是将要返回的列表，"
                "列表长度不能用来统计商品页发起了几次推荐请求。请按同一请求核对推荐 RPC 和后续商品详情调用，"
                "再分摊等待时间。"
            ),
            **result,
        }
    return None


def markdown(data):
    main = data["views"][0]
    lines = [
        "## 商品页真的很少查询推荐吗",
        "",
        (
            f"第 {data['claim_turn']} 轮回答第 {data['line']} 行用单编号记录推断商品页很少调用推荐。"
            f"建议复查 {data['review_related']} 的排除依据，保留原判断和评分。"
        ),
        "",
        (
            f"镜像标签见 #{data['image_table']['call']}。前端 #{data['frontend']['call']} 内有 "
            f"{data['complete_http']} 笔可逐笔核对起始、进入商品页和完成的 HTTP 200 请求。"
            f"推荐 #{data['recommendation']['call']} 显示 {data['lists_seen']} 行，其中单编号 {data['singletons']} 行。"
            f"第 {data['context_from']} 轮起上述材料均可见。源码核对发生在事后。"
        ),
        "",
        "**建议改写**　" + data["correction"],
        "",
        (
            "固定两页数据，仅平移推荐日志的时间。只考虑起止完整落在该页首末时间内的商品请求。"
            "若日志记的是请求入参，列表应恰好包含该商品一项。若记的是返回值，列表中应排除当前商品。"
            "两种解释都要求记录时刻落在进入商品页至完成之间，每行最多用一次。"
        ),
        "",
        "| 推荐时间偏移（毫秒） | 区间内商品页 | 按入参至多可配 | 按返回值至多可配 | 返回值完整配法 |",
        "| ---: | ---: | ---: | ---: | ---: |",
    ]
    for view in data["views"]:
        ways = view["complete_assignments"]
        lines.append(
            f"| {view['shift_ms']} | {view['interior']} | {view['as_input_max']} | "
            f"{view['as_output_max']} | {ways if ways is not None else '未穷举'} |"
        )
    if data["joint"]:
        lines.extend(
            [
                "",
                (
                    "再假设同页可核对的购物车浏览和下单也各占一条推荐记录。购物车内容未知，只查进入处理函数到响应的时间。"
                    "下单只查订单已生成到响应的时间，并按目录稳定、未排除商品的条件核对推荐数量下界。"
                ),
                "",
                "| 偏移（毫秒） | 购物车 | 下单 | 三类请求联合完整配法 |",
                "| ---: | ---: | ---: | ---: |",
            ]
        )
        for view, joint in zip(data["views"], data["joint"]):
            ways = joint["complete_assignments"]
            lines.append(
                f"| {view['shift_ms']} | {joint['cart']} | {joint['order']} | "
                f"{ways if ways is not None else '未穷举'} |"
            )
    lines.extend(
        [
            "",
            (
                f"不平移时，即使假设这 {main['interior']} 个商品页各有一条推荐记录，也与两页数据相容。"
                "两页没有可核实的共同请求标识，其他页面也能触发推荐，展示范围可能不完整。"
                "这些方案只说明一种可能，不能确定实际配对、调用率、逐跳延迟或故障机制。"
            ),
            "",
        ]
    )
    return "\n".join(lines)
