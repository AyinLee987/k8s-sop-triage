"""Check the two cited frontend lifetimes using only a verified pending history.

No archive, hidden log lines, response metadata outside the rendered exchange
or later model choice is consulted. This is not a general concurrency detector.
"""

from __future__ import annotations

import re

from triage import (
    cart_claim,
    decision_clocks,
    dispatch_review,
    frontend_clock,
    log_stages,
    query_review,
    tool_coach,
    tool_evidence,
)
from triage import (
    currency_timing as timing,
)

_LOG = "fetch_pod_logs"
_SERVICES = (timing._FE, timing._CO, timing._FX)


def _pages(history):
    """Abstain on a disputed successful log page, including alternate pages."""
    facts = {k: [] for k in _SERVICES}
    pods = {}
    clocks = {}
    pids = set()
    used = total = 0
    # _arrivals validates the links but returns them in issue order.
    replies = (m["tool_call_id"] for m in history if m["role"] == "tool")
    arrival = {cid: n for n, cid in enumerate(replies, 1)}
    for pos, req, reply in tool_coach._arrivals(history, latest_only=False):
        returned = arrival[req["id"]]
        fn = req["function"]
        if fn["name"] != _LOG:
            continue
        raw = reply["content"]
        total += len(raw)
        if total > 8_000_000:
            return None
        sent = query_review._object(fn["arguments"])
        if not sent:
            # A rejected call with no parseable arguments cannot supply any page.
            error, body = tool_evidence.unpack(raw, None, req["id"], _LOG)
            if (
                not error
                and raw.startswith(tool_evidence._META)
                and re.fullmatch(r'Tool call failed: Missing param "[a-z_]+":\s*', body)
            ):
                continue
            return None
        params = {"exclude_filter": None, **sent}
        service = log_stages._request_service(params)
        if service not in facts:
            if service or (params.get("namespace") and params["namespace"] != "boutique"):
                continue
            return None
        issue, text = tool_evidence.unpack(raw, sent, req["id"], _LOG, require_echo=True)
        if issue or reply.get("name") != _LOG or not tool_evidence.status_ok(reply, "success"):
            return None
        if log_stages._formatted_empty(params, text):
            continue
        page = decision_clocks._page(pos, req, reply)
        if not page:
            return None
        event, lines, footer, counts, multiple, args = page
        if multiple or event["service"] != service or len(lines) != counts[1]:
            return None
        body = "\n".join(s for _, s in lines)
        if service == timing._FX and not timing._currency_page(body):
            continue
        used += 1
        if used > 48 or pods.setdefault(service, args["pod_name"]) != args["pod_name"]:
            return None
        rows = timing._read(body, args, footer, service)
        if not rows:
            return None
        if service == timing._FX:
            if any(set(r.data) != {"hostname", "message", "name", "pid", "severity", "time"} for r in rows):
                return None
            pids.update(r.data["pid"] for r in rows)
        if service == timing._FE:
            check = frontend_clock.measure(event, args, counts, body, footer)
            if not check:
                return None
            clocks[pos["issued"]] = check["pairs"]
        ref = {**pos, "returned": returned, "omitted": counts[3]}
        facts[service].append((ref, rows))
    if len(pids) != 1 or not all(facts.values()):
        return None
    return facts, pods, clocks


def _inspect(history, claim):
    i, j, k, home, wait, obj = claim
    turns, _ = dispatch_review._inventory(history, complete=True)
    first = next(n for n, m in enumerate(history) if m["role"] == "assistant")
    if any(
        m["role"] != "tool" and (m["role"] != "assistant" or not m.get("tool_calls")) for m in history[first:]
    ):
        return None
    result = _pages(history)
    if not result:
        return None
    facts, pods, clocks = result
    pod = pods[timing._FX]
    if obj not in (timing._FX, pod, f"boutique/Pod/{pod}", f"boutique/pod/{pod}"):
        return None
    if any(
        row.msg == timing._LIST and timing._fits(row.time, home[2])
        for _, rows in facts[timing._FX]
        for row in rows
    ):
        return None
    candidates = sum(len(rows) >= 7 for _, rows in facts[timing._FE])
    if candidates * len(facts[timing._CO]) * len(facts[timing._FX]) > 64:
        return None
    (hit,) = timing._results(facts, home, wait)
    (pair,) = (
        p
        for p in clocks[hit["frontend"]["issued"]]
        if p["order"] == [hit["order_lines"][0], hit["order_lines"][-1]]
        and p["home"] == [hit["home_lines"][0], hit["home_lines"][-1]]
    )
    if pair["relation"] != "order_first" or timing._ms(pair["distance_ns"]) != hit["order_to_home_ms"]:
        return None
    return {
        "version": 1,
        "turn": turns + 1,
        "state": "check_only",
        "fields": [f"root_causes.{i}.evidence.{n}" for n in (j, k)],
        "sources": {key: hit[key] for key in ("frontend", "checkout", "currency")},
        "context_from": hit["context_from"],
        "pair": pair,
        "list_line": hit["home_list_line"],
        "converted_line": hit["home_gap_lines"][-1],
    }


def review(history, pending):
    try:
        if claim := timing._citations(cart_claim._report(pending)):
            return _inspect(history, claim)
    except (
        ValueError,
        TypeError,
        IndexError,
        KeyError,
        AttributeError,
        RecursionError,
        OverflowError,
        StopIteration,
    ):
        return None
    return None


def describe(note):
    fe = note["sources"]["frontend"]
    fx = note["sources"]["currency"]
    pair = note["pair"]
    return (
        f"请对照 {' 和 '.join(note['fields'])}。三页依据从第 {note['context_from']} 轮起可见。"
        f"前端发出 #{fe['issued']}、回包 #{fe['returned']}，正文第 {pair['order'][-1]} 行下单结束，"
        f"{pair['distance_ns'] / 1e6:.6f} 毫秒后，第 {pair['home'][0]} 行所举首页才开始。"
        "这两笔未重叠，仍可能另有未展示的并发首页。"
        f"货币服务发出 #{fx['issued']}、回包 #{fx['returned']}，正文第 {note['list_line']} 行是支持币种查询，"
        f"第 {note['converted_line']} 行是换汇成功。跨服务时钟未校准，没有共同 RPC 编号，无法确认等待发生在哪一段。"
    )
