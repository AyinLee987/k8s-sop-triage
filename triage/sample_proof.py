"""Retrospective evidence available at each turn of a locally indexed frontend poll.

Only anonymized counts, call numbers and finite choices leave this module.
The private join is never treated as a fact available to the model.
"""

from __future__ import annotations

from itertools import combinations, groupby
from operator import itemgetter

from triage import matched_bounds, remediate, route_prompt, symptom_scope
from triage.reviewer import digest

_FIELDS = ("requests", "slow_180ms", "checkout_attempts", "p50_ms", "p90_ms", "p99_ms")
_LABELS = {"yes": "支持", "no": "反驳", "unknown": "未知"}
_MAX_SUBSETS = 4096
_MAX_WORK = 200_000


def _public(record, stats):
    """Omit the checkout median when the actual initial message did not show it."""
    if not stats["slow_180ms"]:
        return None
    lines = [s for s in symptom_scope._user_lines(record) if s.startswith(symptom_scope.MARKER)]
    visible = {key: stats[key] for key in _FIELDS}
    if lines == [symptom_scope.MARKER + remediate.describe(stats, checkout=True)]:
        visible["checkout_p50_ms"] = stats["checkout_p50_ms"]
    elif lines != [symptom_scope.MARKER + remediate.describe(stats, checkout=False)]:
        return None
    if routes := route_prompt.exposed(record, stats):
        visible["route_ge180"] = routes["POST /cart/checkout"]["ge180"]
    elif (count := route_prompt.exposed_compact(record, stats)) is not None:
        visible["route_ge180"] = count
        visible["route_count_mode"] = route_prompt.COMPACT_MODE
    return visible


def _infer(public, matched):
    # A first-turn count survives later log conflicts. Those affect only the private join.
    if "route_ge180" in public:
        n = public["route_ge180"]
        return {"low": n, "high": n, "decision": "yes" if n == public["slow_180ms"] else "no"}
    return matched_bounds.infer(public, list(matched.values()))


def _prefixes(ledger):
    """Yield a mutable prefix only after all pages from the same turn have arrived."""
    known, by_call = {}, {}
    for turn, pages in groupby(ledger, key=itemgetter(0)):
        calls = []
        for _, call, target, entries in pages:
            calls.append(call)
            found = by_call[call] = set()
            for req, item in entries:
                if item is not None:
                    found.add(req)
                value = (target, item) if item is not None else None
                if known.setdefault(req, value) != value:
                    known[req] = None  # permanent, even in a subset of these pages
        yield turn, calls, known, by_call


def _support(public, turn, matched, pages, initial, answer):
    """Fix conflicting IDs before deletion. Repeated pages can independently supply a match."""
    if answer == "unknown":
        return None
    base = {"turn": turn, "minimum": True}
    if initial["decision"] == answer:
        return {**base, "calls": [], "essential": []}
    active = {call: reqs & matched.keys() for call, reqs in pages.items() if not reqs.isdisjoint(matched)}
    ids = sorted(active)
    if len(ids) > 12 or 2 ** len(ids) > _MAX_SUBSETS or len(matched) * 2 ** len(ids) > _MAX_WORK:
        return {"turn": turn, "minimum": False, "calls": ids, "essential": None}

    cache = {}

    def sufficient(selection):
        covered = frozenset().union(*(active[i] for i in selection))
        if covered not in cache:
            test = matched_bounds.infer(public, [matched[req] for req in covered])
            if not test or test["decision"] not in ("unknown", answer):
                raise ValueError("inconsistent partial evidence")
            cache[covered] = test["decision"] == answer
        return cache[covered]

    needed = [i for i in ids if not sufficient([j for j in ids if j != i])]
    for size in range(max(1, len(needed)), len(ids) + 1):
        for group in combinations(ids, size):
            if sufficient(group):
                return {**base, "calls": list(group), "essential": needed}
    raise ValueError("missing full proof")


def attach(record, stats, sample, ledger, view):
    public = _public(record, stats)
    if not public or not (initial := _infer(public, {})):
        return view
    first = _support(public, 1, {}, {}, initial, initial["decision"])
    rounds, cache = [], {}
    # Only first sight and conflict affect identity. Cache the private join per request.
    for turn, calls, known, by_call in _prefixes(ledger):
        matched = {}
        for req, value in known.items():
            if value is None:
                continue
            item = value[1]
            if req not in cache:
                cache[req] = sample.classify(req, item, public["requests"]) == "matched"
            if cache[req]:
                matched[req] = (item.path == remediate.CHECKOUT, item.ms)
        result = _infer(public, matched)
        if not result:
            return view
        rounds.append({"turn": turn, "calls": calls, "matched": len(matched), **result})
        if first is None and result["decision"] != "unknown":
            first = _support(public, turn, matched, by_call, initial, result["decision"])
    if not rounds or rounds[-1]["matched"] != view["matched"]:
        return view
    final = (
        first
        if first and first["turn"] == turn
        else _support(public, turn, matched, by_call, initial, result["decision"])
    )
    return _timeline(view, public, initial, rounds, first, final)


def _timeline(view, public, initial, rounds, first, final):
    proof = {"initial": initial, "rounds": rounds, "first": first, "final": final}
    if "route_ge180" in public:
        proof["route_ge180"] = public["route_ge180"]
        if public.get("route_count_mode") == route_prompt.COMPACT_MODE:
            proof["route_count_mode"] = route_prompt.COMPACT_MODE
    return _seal(view, proof)


def _seal(view, proof):
    # Detect accidental mixing or editing. This is not authentication.
    mark = digest({"basis": view, "evidence": proof})
    version = 4 if "route_ge180" in proof else 3
    return {**view, "version": version, "proof": {**proof, "checksum": mark}}


def _support_ok(info, turn, initial, available):
    if turn is None:
        return info is None
    if not isinstance(info, dict) or set(info) != {"turn", "calls", "essential", "minimum"}:
        return False
    if type(info["turn"]) is not int or info["turn"] != turn or type(info["minimum"]) is not bool:
        return False
    for key in ("calls", "essential"):
        seq = info[key]
        if key == "essential" and not info["minimum"]:
            return seq is None and bool(info["calls"]) and initial["decision"] == "unknown"
        if (
            not isinstance(seq, list)
            or any(type(i) is not int or i not in available for i in seq)
            or seq != sorted(set(seq))
        ):
            return False
    return bool(info["calls"]) == (initial["decision"] == "unknown") and set(info["essential"]) <= set(
        info["calls"]
    )


def validate(record, stats, ledger, view, supplied):
    """Verify a saved timeline's public structure and aggregate constraints, not its private join."""
    public = _public(record, stats)
    if not public or not isinstance(supplied, dict) or not (initial := _infer(public, {})):
        return None
    rounds, seen = [], {}
    first_turn = None if initial["decision"] == "unknown" else 1
    actual = sum(view["matrix"]["checkout"][1:])
    surviving = {p["call"]: p["matched"] for p in view["pages"]}
    floor = 0
    for turn, calls, known, _ in _prefixes(ledger):
        seen.update(dict.fromkeys(calls, turn))
        part = supplied["rounds"][len(rounds)]
        low, high, count = part["low"], part["high"], part["matched"]
        floor += sum(surviving[call] for call in calls)
        if any(type(n) is not int for n in (low, high, count)):
            return None
        if not initial["low"] <= low <= actual <= high <= initial["high"]:
            return None
        if not floor <= count <= min(public["requests"], sum(v is not None for v in known.values())):
            return None
        if not count and (low, high) != (initial["low"], initial["high"]):
            return None
        slow = public["slow_180ms"]
        answer = "yes" if low == slow else "no" if high < slow else "unknown"
        if first_turn is None and answer != "unknown":
            first_turn = turn
        rounds.append(
            {"turn": turn, "calls": calls, "matched": count, "low": low, "high": high, "decision": answer}
        )
    if not rounds or rounds[-1]["matched"] != view["matched"]:
        return None
    first, final = supplied["first"], supplied["final"]
    final_turn = rounds[-1]["turn"] if rounds[-1]["decision"] != "unknown" else None
    if not _support_ok(
        first, first_turn, initial, {k for k, t in seen.items() if first_turn and t <= first_turn}
    ):
        return None
    if not _support_ok(final, final_turn, initial, set(seen)):
        return None
    return _timeline(view, public, initial, rounds, first, final)


def _numbers(ids):
    return "、".join(f"#{i}" for i in ids)


def _explain(name, support):
    if not support["calls"]:
        return f"{name}只需初始摘要。"
    scope = "最少可以只保留" if support["minimum"] else "一组充分调用为"
    calls = _numbers(support["calls"])
    essential = support["essential"]
    if essential is None:
        qualifier = "组合较多，未搜索最小集合。"
    elif len(essential) == 1:
        qualifier = f"去掉 {_numbers(essential)} 后，即使保留其余页面也无法得出这项判断。"
    elif essential:
        qualifier = f"分别去掉 {_numbers(essential)} 中的任一页，判断都会失去依据。"
    else:
        qualifier = "逐一去掉单页时，没有哪一页单独不可替代。"
    return f"{name}{scope} {calls}。{qualifier}"


def markdown(proof):
    if not proof:
        return ""
    initial, first, final = proof["initial"], proof["first"], proof["final"]
    lines = [
        "",
        "### 哪一轮的证据足以核实所有慢请求是否都是下单",
        "",
        (
            "按 ≥180 毫秒统计，包含失败下单。每轮只使用此时已可见、事后能与原采集逐笔确认的记录，"
            "以及初始消息实际展示的监控数字。并发返回一起处理。完整交叉表不参与推断。"
            "表中只列可核对来源的成功前端日志页，空返回和其他调用不会增加证据。"
        ),
        "",
        "| 可见轮次 | 本轮调用 | 累计确认 | 慢下单范围 | 对全称判断 |",
        "|---|---|---:|---:|---|",
        f"| 初始 | 无 | 0 | {initial['low']} 至 {initial['high']} | {_LABELS[initial['decision']]} |",
    ]
    previous = initial["decision"]
    withdrawals = []
    for row in proof["rounds"]:
        if previous != "unknown" and row["decision"] == "unknown":
            withdrawals.append(row["turn"])
        previous = row["decision"]
        lines.append(
            f"| {row['turn']} | {_numbers(row['calls'])} | {row['matched']} | "
            f"{row['low']} 至 {row['high']} | {_LABELS[previous]} |"
        )
    lines.append("")
    if "route_ge180" in proof:
        compact = proof.get("route_count_mode") == route_prompt.COMPACT_MODE
        source = "精简统计" if compact else "初始路由表"
        lines.append(
            f"第 1 轮的{source}已列出 {proof['route_ge180']} 笔慢下单。"
            "结合摘要中的慢请求总数即可判断，无需任何工具页。"
        )
    elif first:
        lines.append(_explain(f"第 {first['turn']} 轮首次证据充分，", first))
    if withdrawals:
        turns = "、".join(map(str, withdrawals))
        lines.append(f"第 {turns} 轮出现冲突，先前的判断被撤回。")
    if not final:
        lines.append("截至最后一页，已配对的证据仍不足以作出判断。")
    elif first != final and "route_ge180" not in proof:
        lines.append(_explain("复核全部页面后，", final))
    lines.extend(
        [
            "",
            (
                "移除某页时固定其他已见页面，已经冲突的请求不会恢复。"
                "逐笔配对仅在本地事后进行，不能据此认定模型当时知道哪些请求属于监控样本。"
            ),
        ]
    )
    return "\n".join(lines) + "\n"
