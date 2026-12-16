"""Compare one-pass window predictions to independent pinned filters using synthetic row identities."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import log_window_repro as pinned
from triage import log_observer
from triage import log_window_delta as delta


def examples():
    yield from pinned.CASES
    for name, start, end, stamps in (
        ("ended_early", 250, 900, (0,)),
        ("hidden_at_limit", 800, 1000, (500, 910, 1000)),
        ("limit_displacement", 800, 1600, (910, 1000, 1400)),
        ("bypass_displacement", 500, 830, (None, 600)),
        ("tied_clocks", 500, 830, (0, 0, 500, 500, 830, 830)),
        ("mixed_filter", 500, 830, (0, 500, 600, 700, 800, 900)),
    ):
        yield pinned.Case(name, start, end, tuple((s, s or 0) for s in stamps), ())


def _require(ok):
    if not ok:
        raise ValueError("unexpected pinned log window membership")


def _run(api, case, limit, *, measure=False):
    text = pinned._input(case)
    if case.name == "mixed_filter":
        text = text.replace('"index": 0', '"index": 0, "skip": true').replace(
            '"index": 1, "message": "synthetic event"', '"index": 1, "message": "other"'
        )
    params = api.FetchPodLogsParams(
        namespace="boutique",
        pod_name="frontend-synthetic",
        start_time=pinned._at(case.start, case.offset_h),
        end_time=pinned._at(case.end, case.offset_h),
        limit=limit,
        filter="synthetic event",
        exclude_filter="skip",
    )
    logs = api._parse_kubectl_logs(None, text).logs
    if measure:
        clocks = []

        def clock(**kw):
            value = api.TimeFilter(**kw)
            clocks.append((value.start_ms, value.end_ms))
            return value

        filtered = log_observer._local(api.filter_logs, TimeFilter=clock)(logs, params)
        _require(len(clocks) == 1)
        info = delta.observe(logs, params.model_dump(), clocks[0], filtered)
        _require(info is not None)
    else:
        filtered = api.filter_logs(logs, params)
        info = None
    ids = [json.loads(line.content)["index"] for line in filtered[0]]
    _require(len(ids) == len(set(ids)))
    return ids, info


def _check(series, old, new, bypass):
    a, b = set(old), set(new)
    _require(
        series
        == {
            "shared": len(a & b),
            "effective_only": len(a - b),
            "requested_only": len(b - a),
            "effective_unverified": len(a & bypass),
            "requested_unverified": len(b & bypass),
        }
    )


def reproduce(source):
    original = pinned._load(source)
    corrected = pinned._load(source)
    pinned.install(corrected.filter_logs.__globals__)
    pinned.check_loaded(corrected)
    rows = []
    for case in examples():
        bypass = {i for i, (stamp, _) in enumerate(case.clocks) if stamp is None}
        for limit in (1, 2, None):
            old, info = _run(original, case, limit, measure=True)
            # Neither original lookup uses any row or clock from the references.
            old_control, _ = _run(original, case, limit)
            new, aligned = _run(corrected, case, limit, measure=True)
            new_control, _ = _run(corrected, case, limit)
            all_old, _ = _run(original, case, None)
            all_new, _ = _run(corrected, case, None)
            _require(old == old_control and new == new_control)
            _require(aligned["aligned"] and aligned["effect"] == "unchanged" and not delta.describe(aligned))
            _check(info["eligible"], all_old, all_new, bypass)
            _check(info["displayed"], old, new, bypass)
            _require((info["effect"] == "same_size_swap") == bool(old != new and len(old) == len(new)))
            rows.append({"case": case.name, "limit": limit, "old": old, "new": new, "delta": info})
    return {
        "sha": pinned.SHA,
        "synthetic": True,
        "summary": {
            "pairs": len(rows),
            "changed": sum(r["old"] != r["new"] for r in rows),
            "effects": dict(sorted(Counter(r["delta"]["effect"] for r in rows).items())),
        },
        "cases": rows,
    }


def render(data):
    lines = [
        "# 保留原过滤条件，按请求的毫秒边界重新计数",
        "",
        "以下为独立合成对照。编号对应合成输入的行序，从 0 开始。分别用整秒与毫秒实现读取相同输入。在看到对照结果前，观察器已经根据整秒实现得到的容器时刻算出两边差异。",
        "",
        "| 场景 | 上限 | 整秒版行号 | 毫秒版行号 | 观察结果 |",
        "|---|---:|---|---|---|",
    ]
    names = {
        "same_size_swap": "等量换行",
        "size_change": "数量变化",
        "empty_to_rows": "空页变为有行",
        "rows_to_empty": "有行变为空页",
        "limited": "只影响上限前",
        "unchanged": "选中行相同",
    }

    def display(ids):
        return ", ".join(map(str, ids)) or "空"

    for row in data["cases"]:
        lines.append(
            f"| {row['case']} | {row['limit'] or '不限'} | {display(row['old'])} | {display(row['new'])} | {names[row['delta']['effect']]} |"
        )
    return "\n".join(
        [
            *lines,
            "",
            "缺少容器时刻的行可能绕过过滤。结果只说明容器时间判断影响了哪些行，无法推断哪一行更能解释故障。",
            "",
        ]
    )


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--source", type=Path, required=True)
    p.add_argument("--json", action="store_true")
    args = p.parse_args(argv)
    data = reproduce(args.source)
    if args.json:
        print(json.dumps(data))
    else:
        print(render(data), end="")


if __name__ == "__main__":
    main()
