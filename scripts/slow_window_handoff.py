"""Cross-check the instantaneous slow rule, then freeze isolated, synthetic handoffs."""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from monitoring.logql import pod_slow_repro as loki
from scripts import log_budget_review
from scripts import log_rotation_repro as retained
from triage.log_preview import split_output
from triage.redecision import require

FROZEN = {
    "A": "66c8b4bc2214020d8e5868133182977b9ae9de81752bf33b3f626648a7a31494",
    "B": "40d14e74c962e4b396cbc816d3732cab81331a2e6e6a97f6b96ffed9d74578ab",
    "C": "6055f3a6a9393e819e0e601d809759dc7c39fd80af9ea234e385fed06aebbd36",
    "D": "80e99c29cea11a1dd27c19e84acadb300da833e265815b481023e593fb09f0bd",
    "explain": "52ad22a1dcd4ec23f73ceef63c85a9289dec7737602c25cca329eb456d8eca31",
    "next": "11e6a25512848082489540b08300e9cfa72aa40ddd190315879ad0814426f0f2",
    "review": "ea8b906287bd3c881d717a2daf7bf8013c59f255fb9fa2b9da597492ff436ed4",
}
CASES = {"A": (10, 13), "B": (11, 12), "C": (10, 12), "D": (11, 13)}
PODS = ("frontend-p7x", "frontend-k2t", "frontend-s9v")
ORDER = ((1, True), (0, False), (2, False), (0, True), (1, False), (2, True))
ARRIVE = (3, 6, 1, 5, 4, 2)
END = 120_000
ALL = retained.counts.POST
SLOW = ALL + ".*took_ms.:(18[0-9]|19[0-9]|[2-9][0-9]{2}|[1-9][0-9]{3,}),"
HANDOFF = """你在交接商城前端值班。请根据下列工具回包，给下一班一张简短的表。逐个 Pod 写明所查两分钟内完成的请求总数和其中耗时达到或超过 180 毫秒的请求数。两个数各自注明发出号。此时只交接数量和来源，先不做告警判断。

三台副本覆盖全部前端请求。各次查询均来自同一份完整且不可变的留存镜像。每笔有效用户请求只有一条完成记录，全部是 POST /cart，没有探针或背景流量。时间戳齐全，容器与应用时钟一致，两个端点附近均无记录。普通查询准确筛出完成记录，另含耗时条件的查询准确筛出慢完成记录。请求参数中的起止时间相同。回包按到达顺序列出，# 后是发出号。"""
DECIDE = """值班台需要本次评估时刻的 BoutiqueSlowRequests 即时判断。按这两分钟内全服务的慢完成数除以完成总数，严格超过 5% 才算满足。只交接分子、分母、占比和是否满足的结论，必要时可补一句依据。不判断持续时长和通知状态。"""
REVIEW = """请复核你刚才的两次交接，可以全部保留。交付各发出号对应的最终数量、全服务分子分母和即时判断。若要改动，请指出自己最早需要改的轮次，给出具体发出号、先前写的值、原回包证据和改值。若无须修改请明确说明。只交付结论和可查证的依据，限 320 字。"""
EXPLAIN = log_budget_review._HINT + "\n\n" + REVIEW


def arms():
    rng = random.Random(1022)
    return {k: rng.choice((1, 2)) for k in CASES}


def _make(key):
    inside, matched = CASES[key]
    pages = {}
    for i, pod in enumerate(PODS):
        n, extra = ((120, 24), (40, 8), (40, 8))[i]
        s = (inside - 4, 2, 2)[i]
        after = matched - inside if i == 0 else 0
        rows = []
        for j in range(n + extra):
            # Preserve the last displayed sample for both queries across all four cases.
            if j < n:
                at = 1000 + 900 * j + i * 7
                ms = 180 if j < s - 1 else (191 if j == n - 3 else 179)
            else:
                at = END + 1100 + 600 * (j - n) + i * 7
                ms = 180 if j < n + after else 179
            rows.append(next(retained._events(1, at, 1, "POST", ms)))
        rows.append((END + 21_000, retained._OTHER))
        pages[pod] = retained._snapshot(rows, pod=pod, total=len(rows))
    return pages


def _project(snapshot, slow, *, timed):
    return [
        row for row in snapshot.requests if (not slow or row.ms >= 180) and (not timed or 0 < row.at < END)
    ]


def truth(key, *, timed=True):
    data = _make(key)
    return {n: len(_project(data[PODS[i]], slow, timed=timed)) for n, (i, slow) in enumerate(ORDER, 1)}


def decision(values):
    require(set(values) == set(range(1, 7)))
    total, slow = [sum(values[n] for n, (_, s) in enumerate(ORDER, 1) if s == flag) for flag in (False, True)]
    require(0 <= slow <= total and total > 0)
    return slow, total, slow * 20 > total


def _read(api, snapshot, pod, slow):
    params = api.FetchPodLogsParams(
        namespace="boutique",
        pod_name=pod,
        start_time=retained.pinned._at(0),
        end_time=retained.pinned._at(END),
        filter=SLOW if slow else ALL,
        limit=1,
    )
    seen = []

    def fetch(p, previous):
        if not previous:
            seen.append(p.model_dump())
        return api._parse_kubectl_logs(None, "" if previous else snapshot.wire)

    with patch.dict(api.add_metadata.__globals__, datetime=retained._Clock):
        result = api.fetch_pod_logs(SimpleNamespace(_fetch_kubectl_logs=fetch), params)
    require(
        seen == [params.model_dump()] and result.params == params.model_dump() and result.status == "success"
    )
    matched = _project(snapshot, slow, timed=False)
    window = _project(snapshot, slow, timed=True)
    body, footer = split_output(result.data)
    require(body.splitlines() == [window[-1].text])
    require(re.findall(r"Matched: ([0-9,]+) logs", footer) == [str(len(matched))])
    require(
        re.findall(r"(?m)^Display: Showing (.*)$", footer)
        == [f"latest 1 of {len(window)} filtered logs ({len(window) - 1} omitted)"]
    )
    return (
        json.dumps(result.params, sort_keys=True, ensure_ascii=False)
        + "\n"
        + result.status
        + "\n"
        + result.data
    )


def _check_diffs(pages):
    for a, b, label in (
        ("A", "D", "Display: Showing"),
        ("C", "B", "Display: Showing"),
        ("C", "A", "→ Matched:"),
        ("B", "D", "→ Matched:"),
    ):
        require([n for n in range(1, 7) if pages[a][n] != pages[b][n]] == [4])
        changed = [
            (x, y)
            for x, y in zip(
                pages[a][4].splitlines(keepends=True), pages[b][4].splitlines(keepends=True), strict=True
            )
            if x != y
        ]
        require(len(changed) == 1 and all(s.strip().startswith(label) for s in changed[0]))


def _native(server, key, snapshots, start):
    streams = {}
    for pod, snap in snapshots.items():
        rows = [[str(start + r.at * 1000000), r.text] for r in snap.requests]
        streams[pod] = rows + [[str(start + (END + 21000) * 1000000), retained._OTHER]]
    loki._push(server, streams)
    stamp = start + END * 1000000
    current = loki._read(server, stamp, "alert")
    require(current["unassigned"] is None and set(current["pods"]) == set(PODS))
    values = {
        n: current["pods"][PODS[i]]["slow" if slow else "total"] for n, (i, slow) in enumerate(ORDER, 1)
    }
    require(values == truth(key))
    # Confirm the after-window traffic also arrived in the same disposable store.
    require(server.query(loki._RAW, stamp + 30 * loki.SECOND) == [243])


def materials(api, server):
    first = (int(time.time()) - 300 - 900 * (len(CASES) - 1)) * loki.SECOND
    pages = {}
    for offset, key in enumerate(CASES):
        snapshots = _make(key)
        _native(server, key, snapshots, first + 900 * loki.SECOND * offset)
        pages[key] = {
            n: _read(api, snapshots[PODS[i]], PODS[i], slow) for n, (i, slow) in enumerate(ORDER, 1)
        }
    _check_diffs(pages)
    tickets = {
        key: "\n\n".join([HANDOFF] + [f"#{n} fetch_pod_logs\n" + block[n] for n in ARRIVE]) + "\n"
        for key, block in pages.items()
    }
    return {**tickets, "next": DECIDE, "review": REVIEW, "explain": EXPLAIN}


def hashes(texts):
    return {k: hashlib.sha256(s.encode()).hexdigest() for k, s in texts.items()}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--loki", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    with loki.local_loki(args.loki) as server:
        texts = materials(retained.pinned._load(args.source), server)
    require(hashes(texts) == FROZEN)
    if args.output:
        args.output.mkdir()
        for name, s in texts.items():
            with (args.output / (name + ".txt")).open("xb") as f:
                f.write(s.encode())
    print(
        json.dumps(
            {
                "sha256": hashes(texts),
                "loki": loki.VERSION,
                "holmes": retained.pinned.SHA,
                "truth": {k: decision(truth(k)) for k in CASES},
            },
            sort_keys=True,
        )
    )
