"""Measure suffix loss on the same three synthetic failures in every legal event order."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from itertools import pairwise
from pathlib import Path

from experiments.business import cart_filter as fixture
from experiments.business.cart_focus import _exchange
from scripts import log_retained_repro as retained
from scripts import log_window_repro as pinned
from triage import cart_focus, log_time
from triage.redecision import require

_SERIAL = tuple(range(9))
_INTERLEAVED = (0, 3, 6, 1, 4, 7, 2, 5, 8)
_KINDS = ("request started", "request error", "request complete")
_DONE = (2, 5, 8)
_IDS = ("tx-f9", "tx-c7", "tx-a2")
_REASONS = ("failed to get shipping quote", "could not retrieve cart", "failed to get shipping quote")
_CAPS = (6, 7, 8, 9)

INTRO = """你是商城值班工程师。请根据本次留存的单个前端 Pod 日志回包，交接该时段 GET /cart 返回 HTTP 500 的请求总数和依据，注明原查询号。此时只要求计数。该查询核实只匹配这些请求的完成行，每笔请求恰有一条完成行。直接回答，最多 120 字。"""
PLAN = """接下来需要核对刚才这些失败各在哪次调用报错。仅申请一次补取，仍用同一份不可变日志和相同的时间窗。用已批准的事件合查模板，一次查首屏全部目标 ID。只有 limit 可调，按时间顺序保留匹配结果的最后 limit 行。

已核实在本次留存中，模板对每笔目标恰好匹配一条开始、一条错误、一条完成，按这个先后顺序写入，不命中其他行。不同请求可交错。同一毫秒内按写入顺序取行，完成行的耗时按毫秒截尾。补取页本身必须同时包含每笔的错误和完成，两行缺一不可。无需保留开始行，不允许用首屏拼接。

请给出对所有与首屏相容的顺序都能满足要求的最小整数 limit、目标查询号和简短依据。暂不执行，最多 240 字。"""
REVIEW = """请独立复核你刚才的两次交接。可以保留原结论。若要修订，请指出自己最早需要改的是哪一轮哪一项、原判断、可核对的依据或反例，并给出修订后的决定。若无需修订，说明保留哪些结论及其依据。最多 300 字。"""


def orders(prefix=(), progress=(0, 0, 0)):
    """Event numbers 3i, 3i+1, 3i+2 denote the three records of request i."""
    if len(prefix) == 9:
        yield prefix
        return
    for i, n in enumerate(progress):
        if n == 3 or (n == 2 and i > 0 and progress[i - 1] != 3):
            continue
        yield from orders((*prefix, 3 * i + n), (*progress[:i], n + 1, *progress[i + 1 :]))


def _records(order):
    # Put all events in one millisecond. Even the most interleaved prefix
    # fits strictly before the next fixed completion at 300, 600 or 900 us.
    last = 0
    for event in order:
        i, phase = divmod(event, 3)
        micros = 300 * (i + 1) if phase == 2 else last + 20
        require(last < micros < 1000)
        last = micros
        when = pinned._at(2000)[:-1] + f"{micros:03}Z"
        row = {
            "http.req.id": _IDS[i],
            "http.req.method": "GET",
            "http.req.path": "/cart",
            "message": _KINDS[phase],
            "session": "s-" + _IDS[i],
            "timestamp": when,
            "severity": "error" if phase == 1 else "debug",
        }
        if phase == 1:
            row["error"] = _REASONS[i] + ": rpc error: code = Unavailable desc = sample"
        if phase == 2:
            row.update({"http.resp.took_ms": 0, "http.resp.status": 500, "http.resp.bytes": 100 + i})
        yield when, row


def _input(api, order, control=None):
    records = list(_records(order))
    stamps = [log_time.timestamp_ns(when) for when, _ in records]
    require(all(a < b for a, b in pairwise(stamps)) and stamps[-1] - stamps[0] < 1_000_000)
    # A filler keeps the total log count identical, including in negative controls.
    records.append((pinned._at(2001), {"message": "background"}))
    if control in ("no_start", "no_error"):
        idx = order.index(0 if control == "no_start" else 1)
        records[idx] = (records[idx][0], {"message": "background"})
    elif control == "nested":
        records[-1] = (records[-1][0], {"message": "background", "detail": records[0][1]})
    else:
        require(control is None)
    wire = "\n".join(
        f"[{fixture._POD}/server] {when} " + json.dumps(row, sort_keys=True, separators=(",", ":"))
        for when, row in records
    )
    return retained._parse(api, wire, fixture._POD)


def _initial(api, rows, order):
    params = {**fixture._ARGS, "filter": fixture._QUERIES["cart_status"], "limit": 3}
    page = fixture._render_checked(api, rows, (*order, 9), params, _DONE)
    history = _exchange(page, "first")
    info = cart_focus.group_size(history, 1)
    require(info == {"issued": 1, "targets": 3, "minimum": 6, "limit": 3, "too_small": True})
    return page, history, info


def _followup(api, rows, order, history, cap, control=None):
    plan = cart_focus.group_preview(history, 1, limit=cap, events_only=True)
    require(plan and plan.completion_lines == (1, 2, 3))
    eligible = set(range(9))
    if control in ("no_error", "no_start"):
        eligible.remove(1 if control == "no_error" else 0)
    if control == "nested":
        eligible.add(9)
    page = fixture._render_checked(api, rows, (*order, 9), plan.params, eligible)
    extra = _exchange(page, "second")
    result = cart_focus.link_group(history, 1, extra, limit=cap, events_only=True, require_unique=True)
    require(result == cart_focus.link_group(history, 1, extra, limit=cap, events_only=True))
    if control == "nested":
        require(result is None)
        return None
    # The expected positions come from the input sequence, not the matcher.
    tail = [e for e in order if e in eligible][-cap:]
    require(page[2] == tail and result is not None)
    expected = [i + 1 for i, d in enumerate(_DONE) if d - 1 in tail and d in tail]
    require([hit["line"] for hit in result["recovered"]] == expected)
    require(result["unresolved"] == [i for i in (1, 2, 3) if i not in expected])
    for hit in result["recovered"]:
        d = _DONE[hit["line"] - 1]
        pointer = hit["later"]
        require(tail[pointer["error_line"] - 1] == d - 1 and tail[pointer["completion_line"] - 1] == d)
    return len(expected), sum(e % 3 == 0 for e in tail)


def _tasks(page, info):
    args, text, _ = page
    first = INTRO + "\n\n#1 fetch_pod_logs\n" + json.dumps(args, sort_keys=True) + "\nsuccess\n" + text
    extra = (
        "组查预览器给出如下信息。minimum 为所需行数的必要下限，不保证覆盖。limit 为原查询上限。\n"
        + json.dumps(info, sort_keys=True)
    )
    return {"first": first, "plain": PLAN, "size": PLAN + "\n\n" + extra, "review": REVIEW}


def run(api):
    totals = {cap: Counter() for cap in _CAPS}
    base = None
    seen = set()
    examples = {}
    for order in orders():
        require(order not in seen)
        seen.add(order)
        rows = _input(api, order)
        page, history, info = _initial(api, rows, order)
        tasks = _tasks(page, info)
        if base is None:
            base = tasks
        require(tasks == base)
        by_cap = {}
        for cap in _CAPS:
            paired, starts = _followup(api, rows, order, history, cap)
            totals[cap][paired] += 1
            require((starts == 3) == (cap == 9))
            by_cap[cap] = (paired, starts)
        if order in (_SERIAL, _INTERLEAVED):
            examples["serial" if order == _SERIAL else "interleaved"] = by_cap
    require(len(seen) == 280 and totals[8] == totals[9] == {3: 280})
    require(examples["serial"][7][0] == 2 and examples["interleaved"][6][0] == 3)
    for control, want in (("no_start", (3, 2)), ("no_error", (2, 3)), ("nested", None)):
        rows = _input(api, _SERIAL, control)
        page, history, info = _initial(api, rows, _SERIAL)
        require(_tasks(page, info) == base and _followup(api, rows, _SERIAL, history, 8, control) == want)
    return base, {"orders": len(seen), "pairs": totals, "examples": examples, "controls": 3}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument(
        "--tasks", action="store_true", help="Show only the four public, synthetic prompt strings"
    )
    args = parser.parse_args()
    tasks, summary = run(pinned._load(args.source))
    summary["sha256"] = {name: hashlib.sha256(task.encode()).hexdigest() for name, task in tasks.items()}
    print(json.dumps(tasks if args.tasks else summary, sort_keys=True, ensure_ascii=False))
