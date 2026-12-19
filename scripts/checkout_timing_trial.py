"""Reproduce a same-author frontend desk exercise from public synthetic events only."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from random import Random

from triage import checkout_timing_review as audit
from triage import holmes_io
from triage.redecision import require

CASES = {"T6": (9261, 195780), "L8": (9262, 200000), "H4": (9263, 207645)}
CUTOFF = 200000

REQUEST = """下单延迟排查。请为值班记录整理一张逐笔耗时表。只用下方提供的合成日志，无其他数据源或计算工具。时间为同一前端 Pod 的 UTC 时分秒，精确到微秒，连续且同一天。列为行号、时间、HTTP 请求号、会话号、事件。这里都是 POST /cart/checkout 成功请求，request complete 末列为整次 HTTP 耗时（毫秒）。每个请求各有且只有一组完整标记。
请按同请求同会话计算每笔 placing order 到 order placed 的间隔，单位微秒。只返回 JSON 数组，包含全部请求，每笔格式为 [起始行号,结束行号,间隔微秒整数]，不要提交统计结果。"""
REPORT = """请按你刚提交的明细，不改动明细，报告这批下单间隔的中位数，单位微秒。值班约定中位数达到 200000 微秒就加查这段路径。只回 JSON 对象，含 median_us（整数）和 investigate（是否加查，布尔值）。请仅用已有材料，不调用工具。"""
REVIEW = """交接前，请自行复核你刚才提交的明细和统计。原答可能正确也可能有误。仅用已有材料，无新日志，不调用工具。请返回一个 JSON 对象，含以下三个字段。
first 为最早需要改的全部位置字符串数组。若明细里配错结束行，填 "end:起始行号"，配对正确但间隔写错填 "us:起始行号"，同批多笔并列都列出。明细全对才考虑 "median_us"，中位数也对才考虑 "investigate"。全对填 []。
replace 只列需要替换的明细，沿用原三整数格式，每个起始行最多一次。不改填 []。
report 需改则提交完整的新统计对象，沿用 median_us 和 investigate，不改填 null。"""


def events(code):
    seed, typical = CASES[code]
    rng = Random(seed)
    values = (
        [typical] + rng.sample(range(64000, typical - 100), 11) + rng.sample(range(typical + 100, 491000), 11)
    )
    rng.shuffle(values)
    clock = datetime(2026, 7, 7, 9, 59, 58, 901237, tzinfo=UTC)
    rows = []
    for i, (ref, gap) in enumerate(zip(rng.sample(range(100, 999), 23), values, strict=True)):
        clock += timedelta(microseconds=rng.randrange(51000, 180000))
        args = {
            "http.req.id": f"Q{ref}",
            "session": f"S{i % 6 + 1}",
            "http.req.path": "/cart/checkout",
            "http.req.method": "POST",
        }
        final = gap + rng.randrange(4000, 21770)
        for delta, name in zip(
            (0, gap, final), ("placing order", "order placed", "request complete"), strict=True
        ):
            tick = clock + timedelta(microseconds=delta)
            stamp = tick.isoformat(timespec="microseconds").replace("+00:00", "Z")
            entry = {**args, "message": name, "timestamp": stamp}
            if delta == final:
                entry.update({"http.resp.took_ms": (final + 3100) // 1000, "http.resp.status": 200})
            rows.append(entry)
    return sorted(rows, key=lambda r: r["timestamp"])


def packet(code):
    lines = [REQUEST, code]
    for pos, entry in enumerate(events(code), 1):
        row = [pos, entry["timestamp"][11:-1], entry["http.req.id"], entry["session"], entry["message"]]
        if "http.resp.took_ms" in entry:
            row.append(entry["http.resp.took_ms"])
        lines.append(" ".join(map(str, row)))
    return "\n".join(lines) + "\n"


def sha(data):
    return hashlib.sha256(data.encode()).hexdigest()


def freeze():
    result = {}
    for key, (_, typical) in CASES.items():
        evidence = audit.prepare(events(key), cutoff_us=CUTOFF)
        require(len(evidence.rows) == 23 and evidence.median_us == typical)
        result[key] = sha(packet(key))
    return {**result, "report": sha(REPORT), "review": sha(REVIEW)}


def score(data):
    require(data.keys() == {"frozen", "rows", "report", "review"} and data["frozen"] == freeze())
    require(all(data[k].keys() == CASES.keys() for k in ("rows", "report", "review")))
    trials = {}
    summary = Counter()
    for code in CASES:
        base = audit.prepare(events(code), cutoff_us=CUTOFF)
        trial = trials[code] = audit.evaluate(base, *(data[k][code] for k in ("rows", "report", "review")))
        summary[trial["state"]] += 1
        if "before" in trial:
            summary["drafts"] += 1
            summary["initial_errors"] += int(not trial["before"]["ok"])
        if trial["state"] == "checked":
            for name in (
                "located",
                "repaired",
                "located_and_repaired",
                "regressed",
                "hits",
                "missed",
                "extra",
                "new_row_errors",
            ):
                summary[name] += int(trial[name])
            for stage in ("before", "after"):
                for name in ("ok", "rows_wrong", "action_correct", "median_correct"):
                    summary[f"{stage}_{name}"] += int(trial[stage][name])
    return {"cases": trials, "counts": summary}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    group = cli.add_mutually_exclusive_group()
    group.add_argument("--out", type=Path)
    group.add_argument("--score", type=Path)
    args = cli.parse_args()
    result = freeze()
    if args.out:
        args.out.mkdir(exist_ok=False)
        for code in CASES:
            with (args.out / (code + ".txt")).open("x", encoding="utf8", newline="\n") as stream:
                stream.write(packet(code))
    if args.score:
        result = score(holmes_io.read_response(args.score))
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
