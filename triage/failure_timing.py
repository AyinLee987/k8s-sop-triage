"""Local, request-level timing checks for a separate frontend failure observation.

The caller supplies a normalized trajectory and symptom_scope.inspect's view.
No query, request identity or wall-clock timestamp leaves this module.
"""

from __future__ import annotations

import re
from collections import defaultdict

from triage import symptom_scope
from triage.frontend_failures import (
    _AMBIENT,
    _CHECKOUT,
    _MS,
    _ns,
    _observations,
    evidence,
    visible_log_pages,
)
from triage.holmes_io import parse_object


def _selection(record, events, item):
    """Require the original observation, including its earliest supporting page."""
    card = item.get("kind") == "card_rejection"
    if not card and item.get("kind") != "http_500_burst":
        return None
    path = _CHECKOUT[1] if card else "/cart"
    matches = [
        fact
        for fact in evidence(record, events)
        if fact["kind"] == item["kind"] and fact["path"] == path and fact["count"] == item.get("count")
    ]
    if len(matches) != 1 or any(
        type(item.get(k)) is not type(v) or item[k] != v for k, v in matches[0].items()
    ):
        return None
    fact = matches[0]
    for event, failed in _observations(record, events):
        if event["call"] != fact["call"]:
            continue
        # A summary omits the method and IDs. Only recover membership if a
        # single complete group on this page accounts for the entire event.
        groups = defaultdict(dict)
        for req, ((method, route), stamp, refused) in failed.items():
            if route == path and (not card or refused):
                groups[method][req] = stamp
        candidates = []
        for method, members in groups.items():
            times = members.values()
            if len(members) == fact["count"] and (max(times) - min(times) + _MS - 1) // _MS == fact["span_ms"]:
                candidates.append((method, members))
        if len(candidates) == 1:
            return event["target"], fact, *candidates[0]
    return None


def _identifier(value):
    return isinstance(value, str) and bool(value) and value == value.strip()


def _duration(row):
    ms = row.get("http.resp.took_ms")
    # The frontend logs an integer count of milliseconds from a Go duration.
    if type(ms) is int and 0 <= ms <= (2**63 - 1) // _MS:
        return ms
    return None


def _collect(record, events, selection):
    """Keep full rows on their original pages. Only identical completions may repeat."""
    target, fact, method, members = selection
    identities, completions, failures, checkouts = {}, {}, {}, {}
    conflicts, errors = set(), set()
    sources = defaultdict(set)
    pages = {}
    source = visible_log_pages(record, events, ("frontend",))
    for event, body, _ in sorted(source, key=lambda p: (p[0]["visible_from"], p[0]["call"])):
        local = event["target"] == target
        reference = event["visible_from"], event["call"]
        if local:
            page = {
                "call": event["call"],
                "visible_from": event["visible_from"],
                "count": 0,
                "missing": 0,
                "unidentified": False,
            }
            pages[event["call"]] = page
        for line in body.splitlines():
            try:
                row = parse_object(line)
            except (ValueError, RecursionError):
                continue
            if row.get("message") not in ("request complete", "request error"):
                continue
            req, session = row.get("http.req.id"), row.get("session")
            route = row.get("http.req.method"), row.get("http.req.path")
            status = str(row.get("http.resp.status"))
            done = row["message"] == "request complete"
            ok = local and done and route == _CHECKOUT and status == "200"
            if _identifier(req):
                sources[req].add(reference)
            if (
                any(row.get(k, "server") != "server" for k in ("container", "container_name"))
                or isinstance(session, str)
                and (session.lower() in _AMBIENT or session.lower().startswith("b05e0001-"))
            ):
                if _identifier(req):
                    conflicts.add(req)
                continue
            on_page = event["call"] == fact["call"] and done and status == "500"
            # The initial detector omits conflicted IDs. Do not silently
            # reinterpret the remainder as a fully timed cluster.
            if (
                on_page
                and fact["path"] == "/cart"
                and route == (method, "/cart")
                and (not _identifier(req) or req not in members)
            ):
                return None
            if not _identifier(req) or not _identifier(session):
                if ok:
                    page["unidentified"] = True
                if _identifier(req):
                    conflicts.add(req)
                continue
            identity = event["target"], session, route
            if identities.setdefault(req, identity) != identity:
                conflicts.add(req)
            if not done:
                errors.add(req)
                continue
            stamp, ms = _ns(row.get("timestamp")), _duration(row)
            signature = status, stamp, ms
            if completions.setdefault(req, signature) != signature:
                conflicts.add(req)
            if ok:
                checkouts.setdefault(req, (page, stamp, ms))
                if row.get("error") not in (None, ""):
                    errors.add(req)
            if on_page and req in members and stamp == members[req] and ms is not None:
                failures[req] = (stamp, ms)
    if failures.keys() != members.keys() or conflicts.intersection(members):
        return None
    samples, rejected = [], set()
    for req, (page, stamp, ms) in checkouts.items():
        if req in conflicts or req in errors or stamp is None or ms is None:
            page["missing"] += 1
            if req in conflicts or req in errors:
                rejected.update(sources[req])
            continue
        samples.append((stamp, ms))
        page["count"] += 1
    contributing = [p for p in pages.values() if p["count"] or p["missing"] or p["unidentified"]]
    exclusions = [{"call": call, "visible_from": turn} for turn, call in sorted(rejected)]
    return list(failures.values()), samples, contributing, exclusions


def _range(samples):
    times = [ms for _, ms in samples]
    return {"min_ms": min(times, default=None), "max_ms": max(times, default=None)}


def _compare(failures, samples, pages):
    """Count each successful request once against the union of individual failures."""
    result = {
        "count": len(samples),
        **_range(samples),
        "pages": pages,
        "missing": sum(p["missing"] for p in pages),
        "unidentified": any(p["unidentified"] for p in pages),
    }
    keys = (
        "slow_180ms",
        "overlap",
        "boundary",
        "separate",
        "slow_overlap",
        "slow_boundary",
        "slow_separate",
    )
    result.update(dict.fromkeys(keys, 0 if samples else None))
    for end, ms in samples:
        # Duration truncation can move the later start earlier by <1 ms.
        shared = max(min(end, t) - max(end - ms * _MS, t - dt * _MS) for t, dt in failures)
        bucket = "overlap" if shared > 0 else "boundary" if shared >= -_MS else "separate"
        result[bucket] += 1
        if ms >= 180:
            result["slow_180ms"] += 1
            result["slow_" + bucket] += 1
    return result


def inspect(record, trace, scope_view) -> dict | None:
    """Summarize only an unambiguous, fully timed failure from the separate local review."""
    separate = (scope_view or {}).get("separate")
    if trace.get("state") not in ("review", "no_flags") or not isinstance(separate, list) or len(separate) != 1:
        return None
    item = separate[0]
    claim = item.get("claim") if isinstance(item, dict) else None
    if not isinstance(claim, str) or not re.fullmatch(r"root_causes\.[0-9]{1,6}", claim):
        return None
    if type(trace.get("turns")) is not int:
        return None
    events = []
    for event in trace.get("events", []):
        turn, call = event.get("visible_from"), event.get("call")
        if type(turn) is not int or type(call) is not int or not 1 <= call <= len(record.get("tool_calls", [])):
            return None
        if 1 <= turn <= trace["turns"]:
            events.append(event)
    if not (selection := _selection(record, events, item)):
        return None
    _, fact, method, _ = selection
    if not (data := _collect(record, events, selection)):
        return None
    failures, samples, pages, exclusions = data
    checkout = _compare(failures, samples, pages)
    checkout["conflict_pages"] = exclusions
    view = {
        "version": 1,
        "claim": claim,
        "method": method,
        "kind": fact["kind"],
        "path": fact["path"],
        "visible_from": max(p["visible_from"] for p in [fact, *pages, *exclusions]),
        "failed": {
            **{k: fact[k] for k in ("call", "visible_from", "count", "span_ms")},
            **_range(failures),
        },
        "checkout": checkout,
    }

    view["draft"] = _draft(record, trace, view, fact)
    return view


def _draft(record, trace, view, fact):
    """A local alternative sentence, tied to the actual terminal answer. Never an edit instruction."""
    messages = record.get("messages") or record.get("conversation_history") or []
    result = record.get("result", record.get("analysis"))
    good, bad = view["checkout"], view["failed"]
    if (
        not messages
        or not isinstance(result, str)
        or not isinstance(messages[-1], dict)
        or messages[-1].get("role") != "assistant"
        or messages[-1].get("content") != result
        or messages[-1].get("tool_calls")
        or not good["count"]
        or good["missing"]
        or good["unidentified"]
    ):
        return None
    confirmed = symptom_scope.inspect(record, trace, [fact])["separate"]
    if confirmed != [{"claim": view["claim"], **fact}]:
        return None
    if view["kind"] == "card_rejection":
        observed = f"同一笔下单请求出现拒卡错误并返回 500，耗时 {_elapsed(bad)}。"
    else:
        span = f"在不超过 {bad['span_ms']} 毫秒内相继结束" if bad["span_ms"] else "记录的完成时间相同"
        observed = (
            f"日志中 {bad['count']} 笔 {view['method']} /cart 返回 500，"
            f"{span}，单笔耗时 {_elapsed(bad)}。"
            "监控摘要中 5xx 为零，需核对采集范围。"
        )
    return {
        "report_turn": trace["turns"],
        "field": view["claim"] + ".explains",
        "proposed_explains": (
            observed + f"同一 Pod 名下另见 {good['count']} 笔下单返回 200，耗时 {_elapsed(good)}。"
            "现有记录无法量化这些异常对下单延迟的影响。"
        ),
    }


def _elapsed(sample):
    lo, hi = sample["min_ms"], sample["max_ms"]
    return f"{lo} 毫秒" if lo == hi else f"{lo}–{hi} 毫秒"


def markdown(view) -> str:
    if not view:
        return ""
    bad, good = view["failed"], view["checkout"]
    lines = [
        "## 失败与成功请求的耗时",
        "",
        f"调用 #{bad['call']} 从第 {bad['visible_from']} 轮可见。"
        + (
            f"1 笔拒卡请求返回 500，耗时 {_elapsed(bad)}。"
            if bad["count"] == 1
            else f"{bad['count']} 笔 {view['method']} {view['path']} 500 的完成时间跨度不超过 {bad['span_ms']} 毫秒，"
            f"单笔耗时为 {_elapsed(bad)}。完成时间集中不代表请求处理得快。"
        ),
        "",
    ]
    if good["count"]:
        lines.append(
            f"同名 frontend Pod 可核对的 POST /cart/checkout 200 共 {good['count']} 笔，"
            f"耗时 {_elapsed(good)}，其中 {good['slow_180ms']} 笔达到 180 毫秒。"
            f"逐笔与各失败区间比对，估计重叠 {good['overlap']} 笔，边界不确定 {good['boundary']} 笔，"
            f"未见重叠 {good['separate']} 笔。"
        )
        if 0 < good["slow_180ms"] < good["count"]:
            lines.append(
                f"其中慢下单估计重叠 {good['slow_overlap']} 笔，边界不确定 {good['slow_boundary']} 笔，"
                f"未见重叠 {good['slow_separate']} 笔。"
            )
    else:
        lines.append("同名 frontend Pod 暂无可核对的 POST /cart/checkout 200，无法判断是否重叠。")
    if good["missing"]:
        lines.append(f"另有 {good['missing']} 笔成功下单记录时间缺失或证据冲突，未纳入统计。")
    if good["unidentified"]:
        lines.append("另有请求或会话标识不全的记录，无法去重，未纳入统计。")
    if good["conflict_pages"]:
        refs = "、".join(f"#{p['call']}（第 {p['visible_from']} 轮）" for p in good["conflict_pages"])
        lines.append(f"冲突记录涉及调用 {refs}。")
    for page in good["pages"]:
        lines.append(
            f"- 调用 #{page['call']} 从第 {page['visible_from']} 轮可见，新增可核对下单 {page['count']} 笔。"
        )
    lines.extend(
        [
            "",
            (
                f"本次按完整记录回看，所列调用最晚在第 {view['visible_from']} 轮可见。"
                "轮次仅标记调用返回，不能据此还原当时的判断。仅按日志的结束时间和整毫秒耗时反推区间，"
                "相接或相隔不超过 1 毫秒时不能排除重叠。样本不保证覆盖事故窗口或同一 Pod 生命周期。"
                "重叠无法证明因果，未见重叠也不能排除关联或证明延迟贡献为零。"
            ),
        ]
    )
    if draft := view["draft"]:
        lines.extend(
            [
                "",
                "### 建议改写原报告中的一句话",
                "",
                f"第 {draft['report_turn']} 轮最终报告的 `{draft['field']}` 将影响写为零。可改为以下表述，原文已保留。",
                "",
                "> " + draft["proposed_explains"],
            ]
        )
    return "\n".join(lines) + "\n"
