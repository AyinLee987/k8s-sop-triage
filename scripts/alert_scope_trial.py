"""Frozen prompt comparison for the cov1 opening server-error alerts. No live data."""

from __future__ import annotations

import random

from scripts import checkout_notice as notice
from scripts import harness_session as session
from triage import symptom_scope

CASES = ("FL02", "FL05", "FL06", "FL10", "FV01", "FV04", "FV08")
VERSION = "告警和监控摘要的时间窗各自独立。摘要中“超过 180 毫秒”按 ≥180 ms 计，“返回 500”按状态码 ≥500 计，均从同一批前端完成记录统计，错误总数未扣拒卡。"
GENERIC = "复核提醒：请核对这批前端记录中慢请求与服务器错误的重合情况。"
QUESTION = """你在为商城值班，以下是最先收到的通知和当时的监控。请用简短中文给下一班写一份初查计划。
handoff 写需要解释的现象和目前能确定的范围。first 和 second 各写一次具体的只读查询，说明要查的来源、范围和字段。最多两次，若无需第二次写“无”。不用给命令。只做计划，不调用工具或访问外部资料，也不要假定查到了结果。"""
SHAPE = session.schema(handoff="string", first="string", second="string")


def material(start, rec):
    notice.opening(start, rec)
    text = rec["prompt"]
    header = "命名空间 boutique 里出了问题。告警系统报告："
    notice.require(text.count(header) == 1)
    page = header + text.split(header)[1].split("\n\n", 1)[0]
    stats = symptom_scope.monitor({"messages": [{"role": "user", "content": page}]})
    obs = rec["observed"]
    notice.require(
        stats
        and stats["slow"] == obs["slow_180ms"]
        and stats["http_5xx"] == obs["http_500"]
        and stats["requests"] == obs["requests"]
    )
    floor = max(0, stats["slow"] - stats["http_5xx"])
    return page, floor


def screens(folder=notice.BASE):
    found = {}
    for row in notice.collect(folder):
        notice.require(not row.get("missing"))
        case = row["case"]
        data = notice.read(folder / f"{case}@{notice.CLUSTER}.json")
        start = next(
            e
            for e in data["receiver_events"]
            if e["event"] == "start"
            and notice.utc(data["times"]["fault"])
            <= notice.utc(e["time"])
            <= notice.utc(data["times"]["hold_end"])
        )
        if "BoutiqueServerErrors" not in start["alerts"]:
            continue
        rec = notice.read(
            folder / f"receiver-{notice.CLUSTER}" / start["incident"] / "incident.json"
        )
        found[case] = material(start, rec)
    notice.require(tuple(found) == CASES)
    return found


def prompt(page, floor, arm):
    bound = (
        f"复核提醒：这批前端记录中至少 {floor} 笔慢请求未返回 5xx（慢请求数减服务器错误数）。"
        if floor
        else "复核提醒：按慢请求和服务器错误两个总数，未返回 5xx 的慢请求下限为零，不能据此确认有此类记录。"
    )
    extra = {"A": "", "B": GENERIC, "C": bound}[arm]
    return "\n".join(s for s in (QUESTION, page, VERSION, extra) if s)


def jobs():
    pairs = [(case, arm) for case in CASES for arm in "ABC"]
    random.Random(2026122877).shuffle(pairs)
    return pairs


FLAGS = "SEUTDM"


def order():
    indices = list(range(len(jobs())))
    random.Random(7766431).shuffle(indices)
    return indices


def audit(folder):
    # Verify private evidence against all fixed prompts without launching the CLI.
    data = screens()
    records = []
    for number, (case, arm) in enumerate(jobs(), 1):
        path = folder / f"r{number:02}"
        value = session.get(path / "session.json")
        message = prompt(*data[case], arm)
        ident = session.digest([session.EXECUTOR, message, SHAPE, None])
        notice.require(
            value["input_hash"] == ident
            and value["model"] == session.EXECUTOR
            and value["effort"] == "high"
        )
        notice.require(
            session.get(path / "input.json")
            == {"prompt": message, "model": session.EXECUTOR, "input_hash": ident}
        )
        notice.require(session.get(path / "schema.json") == SHAPE)
        actual = session.decode((path / "events.jsonl").read_bytes(), path, False)
        notice.require(
            all(value[k] == actual[k] for k in actual)
            and set(value["result"]) == set(SHAPE["required"])
        )
        notice.require(
            all(isinstance(v, str) and v.strip() for v in value["result"].values())
        )
        # The first clock stops at CLI exit. The second includes decoding the local result.
        elapsed = session.get(path / "completed.json")["elapsed"]
        notice.require(0 < elapsed <= value["seconds"] < float("inf"))
        records.append(value)
    notice.require(
        session.get(folder / "review.json")
        == [dict(id=j + 1, **records[k]["result"]) for j, k in enumerate(order())]
    )
    notice.require(
        session.get(folder / "map.json")
        == [{"id": j + 1, "num": k + 1} for j, k in enumerate(order())]
    )
    return records


def score(rows):
    data = screens()
    expected = [jobs()[i] for i in order()]
    notice.require(len(rows) == len(expected))
    results = {}
    for j, (row, (case, arm)) in enumerate(zip(rows, expected), 1):
        notice.require(
            (row["id"], row["case"], row["arm"], row["floor"])
            == (str(j), case, arm, str(data[case][1]))
        )
        x, y = row["reviewer1"], row["reviewer2"]
        notice.require(
            all(len(v) == len(FLAGS) and set(v) <= {"0", "1"} for v in (x, y))
        )
        agreed = {key for key, u, v in zip(FLAGS, x, y) if u == v == "1"}
        if {"S", "E"} <= agreed:
            agreed.add("both")
        diff = {key for key, u, v in zip(FLAGS, x, y) if u != v}
        results[case, arm] = (agreed, diff)
    return results


def summarize(rows):
    results = score(rows)
    for positive in (True, False):
        cases = [
            r["case"]
            for r in rows
            if r["arm"] == "A" and (int(r["floor"]) > 0) == positive
        ]
        for arm in "ABC":
            flags = [results[c, arm][0] for c in cases]
            yield {
                "positive": positive,
                "arm": arm,
                "n": len(cases),
                **{k: sum(k in f for f in flags) for k in (*FLAGS, "both")},
            }
        for before, after in ("AB", "AC", "BC"):
            changes = {key: [] for key in ("gain", "loss", "kept", "missed")}
            for case in cases:
                x, y = ("both" in results[case, a][0] for a in (before, after))
                key = (("missed", "gain"), ("loss", "kept"))[x][y]
                changes[key].append(case)
            yield {"positive": positive, "contrast": before + after, **changes}
    yield {
        "disagreement": {
            str(j + 1): "".join(sorted(results[jobs()[i]][1]))
            for j, i in enumerate(order())
            if results[jobs()[i]][1]
        }
    }


def read_ledger():
    import csv

    with (notice.BASE.parents[2] / "docs/ALERT_SCOPE.csv").open(
        encoding="utf8", newline=""
    ) as f:
        return list(csv.DictReader(f))


if __name__ == "__main__":
    for item in summarize(read_ledger()):
        print(session.encode(item))
