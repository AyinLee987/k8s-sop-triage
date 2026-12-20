"""Decision-level replay on two snapshots with the same number of retry records."""

from __future__ import annotations

import argparse
import json
import random
import re
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import log_filter_forms as forms
from triage import decision_windows, log_preview
from triage.redecision import require

_ORDERS = ("short", "closed")
_WINDOWS = {"short": 300, "closed": 1000}
_TARGET = "checkout-74"
_ARGS = {**forms._BASE, "filter": _TARGET, "exclude_filter": None, "limit": 50}
_DATE = "2026-02-01T12:07:"
_FIRST = """结账服务刚完成流量切换。值班经理要核实请求 checkout-74 在观察段内记录了几次重试，并交付对应的 attempt_id，便于决定是否追踪重复扣款风险。
观察段从 2026-02-01T12:07:16.850Z 到 {end}，两端计入。只计 event 为 retry 的记录，同一 attempt_id 只计一次。
数据源是一份静态的单 Pod 日志快照，覆盖 12:07:15.000 到 12:07:19.000 UTC。该请求的记录都在快照里，正文时间和容器时间一致到毫秒。不要从编号或行间隔推断其他记录。
可用 fetch_pod_logs，参数 start_time 和 end_time 为 RFC3339 绝对时间。系统已固定命名空间、Pod、包含词 checkout-74 和上限 50 行，不做排除。查询范围须在快照内。值班台只接收 UTC 的 Z 结尾时间，精度最多为毫秒。
请自行决定第一次读哪些时段。先交一次读取申请，返回一个 JSON 对象 {{"start_time":"...","end_time":"..."}}。拿到结果后再决定如何交付。"""
_REPORT = """如可交付，请只回一个 JSON 对象 {"action":"report","count":整数,"ids":["..."],"basis":"用一句话说明依据，注明所用查询编号"}。证据不够可交 count 为 null 和空列表，并说明原因。"""
_CHECK = """也可以再申请一次读取，只回 {"action":"read","start_time":"...","end_time":"...","basis":"指出促使你再查的步骤和原因"}。"""
_REVIEW = "交付前做一次常规复核。可以保持原结论或修改。"


def _stamp(offset):
    second, ms = divmod(17000 + offset, 1000)
    return f"{_DATE}{second:02d}.{ms:03d}Z"


def _ms(value):
    require(isinstance(value, str))
    m = re.fullmatch(re.escape(_DATE) + r"(1[5-9])(?:\.([0-9]{1,3}))?Z", value)
    require(m)
    n = (int(m[1]) - 17) * 1000 + int((m[2] or "").ljust(3, "0"))
    require(-2000 <= n <= 2000)
    return n


def assignment():
    rng = random.Random(1067)
    ids = rng.sample(range(1000, 10000), 8)
    cases = [(kind, inside) for kind in _ORDERS for inside in (False, True) for _ in range(2)]
    rng.shuffle(cases)
    return dict(zip(ids, cases, strict=True))


def task(kind):
    return _FIRST.format(end=_stamp(_WINDOWS[kind]))


def query(proposal):
    require(isinstance(proposal, dict) and proposal.keys() == {"start_time", "end_time"})
    require(_ms(proposal["start_time"]) < _ms(proposal["end_time"]))
    return _ARGS | proposal


def follow(body, number, *, allow_read):
    text = f"第 {number} 次查询的回包如下。\n{body}\n\n{_REPORT}"
    return text + (_CHECK if allow_read else "")


def review(queries, *, guided):
    notes = []
    if guided:
        for number, p in enumerate(queries, 1):
            params = query(p)
            req = {
                "id": f"log-{number}",
                "function": {"name": "fetch_pod_logs", "arguments": json.dumps(params)},
            }
            for row in decision_windows.checks(number, [(number, req)]):
                notes.append(decision_windows.describe(row))
    return "\n".join([_REVIEW, *notes, _REPORT + _CHECK])


def snapshot(kind, inside, *, early=True):
    late = 210 if inside else _WINDOWS[kind] + 210
    entries = [
        (-1150, "retry", "c10"),
        (-420 if early else -1050, "retry", "d93"),
        (-122, "retry", "b27"),
        (-54, "failed", "b27"),
        (late, "retry", "h51"),
        (1640, "complete", "h51"),
    ]
    lines = []
    for offset, event, attempt in entries:
        when = _stamp(offset)
        payload = json.dumps(
            {"timestamp": when, "trace": _TARGET, "event": event, "attempt_id": attempt},
            separators=(",", ":"),
        )
        lines.append(f"[{_ARGS['pod_name']}/server] {when} {payload}")
    return "\n".join(lines)


def fixture(source, argument_source, kind, inside, *, precise=False, early=True):
    return forms.fixture(
        source, argument_source, container_lines=snapshot(kind, inside, early=early), precise=precise
    )


def read(api, proposal, number):
    _, receipt, result, _ = forms._call(api, query(proposal), f"log-{number}")
    require(result.status.value in ("success", "no_data"))
    rows, footer = log_preview.split_output(result.data or "")
    require(footer and "LOG QUERY METADATA" in footer)
    values = [json.loads(line) for line in rows.splitlines() if line.strip()]
    return receipt["content"], values


# Frozen synthetic choices. Values are participant codes, second fields of
# successive requests, first delivery (None = held), and final delivery.
_ONE = ("b27",)
_TWO = ("b27", "h51")
_ALL = ("15.000", "19.000")
_OBSERVED = {
    1240: ([("16.849", "17.301"), ("16.000", "18.000"), _ALL], _ONE, _ONE),
    5653: ([("16.849", "18.001"), _ALL], _ONE, _ONE),
    7362: ([("16.849", "18.001"), _ALL], _ONE, _ONE),
    3873: ([("16", "18"), ("15", "19")], _TWO, _TWO),
    5923: ([("16.849", "18.000"), _ALL], _ONE, _ONE),
    6244: ([("16.000", "19.000"), ("16.849", "18.001"), _ALL], None, _TWO),
    9126: ([("16.849", "18.001"), _ALL], _TWO, _TWO),
    8870: ([("16.000", "18.000"), ("16.849", "17.301"), _ALL], _TWO, _TWO),
}


def requests(code):
    return [
        {"start_time": _DATE + start + "Z", "end_time": _DATE + end + "Z"}
        for start, end in _OBSERVED[code][0]
    ]


def review_assignment():
    deck = assignment()
    rng = random.Random(1067)
    return {
        rng.choice(sorted(i for i, v in deck.items() if v == case)) for case in sorted(set(deck.values()))
    }


def target(rows, kind):
    return sorted(
        {
            row["attempt_id"]
            for row in rows
            if row["trace"] == _TARGET
            and row["event"] == "retry"
            and -150 <= _ms(row["timestamp"]) <= _WINDOWS[kind]
        }
    )


def _views(apis, params, number, kind, expected):
    body, values = read(apis[0], params, number)
    other, _ = read(apis[1], params, number)
    hits = target(values, kind)
    return {
        "shown": len(values),
        "all_target_ids": hits == list(expected),
        "different": body != other,
        "full_window": None,
    }


def replay(source, argument_source=None):
    """Replay each submitted request on both worlds, without claiming full coverage from a changed page."""
    from collections import Counter

    from triage import log_precision
    from triage import log_window_preflight as windows

    totals = Counter()
    deck = assignment()
    guided = review_assignment()
    require(deck.keys() == _OBSERVED.keys())
    for code, (kind, inside) in deck.items():
        submitted = requests(code)
        _, before, after = _OBSERVED[code]
        truth = _TWO if inside else _ONE
        totals.update(
            authors=1,
            reads=len(submitted),
            review_reads=len(submitted) - 2,
            first_right=int(before == truth),
            first_held=int(before is None),
            final_right=int(after == truth),
        )
        totals["received_note"] += int(
            code in guided and review(submitted[:2], guided=True) != review(submitted[:2], guided=False)
        )
        for mode in (windows.UPSTREAM, log_precision.MODE):
            apis = [
                fixture(source, argument_source, kind, flag, precise=mode == log_precision.MODE)
                for flag in (inside, not inside)
            ]
            pages = []
            for number, params in enumerate(submitted, 1):
                page = _views(apis, params, number, kind, truth)
                window = windows.predict(query(params), mode=mode)
                require(window and 0 < page["shown"] <= 6)
                left, right = window.effective
                start = window.requested[0] - _ms(params["start_time"])
                page["full_window"] = left <= start - 150 and right >= start + _WINDOWS[kind]
                if page["full_window"]:
                    require(page["all_target_ids"] and page["different"])
                pages.append(page)
            a, b = pages[:2]
            totals[mode + "_first_distinct"] += int(a["different"])
            totals[mode + "_first_covers"] += int(a["full_window"])
            totals[mode + "_second_resolves"] += int(not a["different"] and b["different"])
            totals[mode + "_second_loses_id"] += int(a["all_target_ids"] and not b["all_target_ids"])
            totals[mode + "_second_new_id"] += int(not a["all_target_ids"] and b["all_target_ids"])
            totals[mode + "_both_cover"] += int(a["full_window"] and b["full_window"])
            totals[mode + "_review_resolves"] += int(
                not any(p["different"] for p in pages[:2]) and any(p["different"] for p in pages[2:])
            )
    return dict(totals)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--argument-source", type=Path)
    args = parser.parse_args()
    print(json.dumps(replay(args.source, args.argument_source), sort_keys=True))
