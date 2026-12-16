"""Freeze visible quote advice before mapping requests back to their archived positions."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import tool_coach_replay, trajectory_cost
from triage import holmes_io, quote_coach, trajectory, turn_replay

_ROLE = {"caller": "前端", "selector": "配送选择器", "shared": "共同就绪目标"}
_ACTION = {
    "configuration": "核对配送配置",
    "versions": "核对版本与生效时间",
    "receiver": "核对原连接的接收进程",
}


def _require(valid):
    if not valid:
        raise ValueError("unaligned quote decision")


def _freeze(messages):
    notes = []
    turns = 0
    for i, message in enumerate(messages):
        if message["role"] != "assistant":
            continue
        turns += 1
        note = quote_coach.advise(messages[:i])
        if note:
            _require(note["decision"] == turns)
            notes.append(note)
    return turns, notes


def _align(note, requests, events):
    for key in _ROLE:
        for item in note[key]:
            issued = item["issued"]
            call, turn, name, _ = requests[issued - 1]
            event = events[call - 1]
            expected = "fetch_pod_logs" if key == "caller" else "kubernetes_jq_query"
            _require(0 < issued <= len(requests) and name == expected and turn == item["turn"])
            _require(event["call"] == call and event["turn"] == turn and event["tool"] == name)
            _require(turn < event["visible_from"] == item["visible_from"] <= note["decision"])
            item["call"] = call


def review(raw):
    messages = holmes_io.evidence_history(raw)
    turns, notes = _freeze(messages)
    projection = turn_replay.project(raw, trajectory.review(raw))
    _require(projection.get("available"))
    requests = tool_coach_replay._requests(messages, raw["tool_calls"])
    known = set()
    prior = None
    for note in notes:
        _align(note, requests, projection["events"])
        # Repeated observations of a selector can still differ in other
        # fields. This marker never declares the underlying tools duplicates.
        for item in note["selector"]:
            item["app_seen_before"] = any(
                prior_item["app"] == item["app"] and prior_item["visible_from"] < item["visible_from"]
                for prior_item in note["selector"]
            )
        for key in _ROLE:
            for item in note[key]:
                # An earlier example from this page may have been vetoed since.
                identity = (key, item["issued"], item.get("peer"), item.get("completion_line"))
                item["first_reference"] = identity not in known
                known.add(identity)
        note["action_changed"] = note["action"] != prior
        prior = note["action"]
    return {"turns": turns, "notes": notes}


def summarize(reviews):
    notes = [item for r in reviews.values() for item in r["notes"]]
    rows = [fact for n in notes for k in _ROLE for fact in n[k] if fact["first_reference"]]
    return {
        "runs": len(reviews),
        "turns": sum(r["turns"] for r in reviews.values()),
        "with_advice": sum(bool(r["notes"]) for r in reviews.values()),
        "decisions": len(notes),
        "first_or_changed": sum(n["action_changed"] for n in notes),
        "references": len(rows),
        "different_position": sum(row["issued"] != row["call"] for row in rows),
        "repeated_app": sum(row.get("app_seen_before", False) for row in rows),
    }


def collect():
    reviews = {
        p.stem: review(holmes_io.read_response(p)) for p in trajectory_cost.sources(trajectory_cost.DEFAULT)
    }
    return {"summary": summarize(reviews), "reviews": {k: r for k, r in reviews.items() if r["notes"]}}


def _detail(k, fact):
    if k == "caller":
        return f"GetQuote 收到 Unimplemented，错误和 500 完成记录在第 {fact['error_line']}、{fact['completion_line']} 行"
    if k == "shared":
        return f"与 {fact['peer']} 共用 {fact['shared']} 个目标"
    ports = {"matches": "端口字段相符", "different": "端口字段存在差异"}.get(fact["ports"], "未核实完整端口")
    suffix = "，同一选择器此前已见" if fact["app_seen_before"] else ""
    return fact["app"] + "，" + ports + suffix


def render(report):
    summary = report["summary"]
    lines = [
        "# 配送报价错误复核",
        "",
        f"逐次核对 {summary['runs']} 份调查的 {summary['turns']} 个决策时点。{summary['with_advice']} 份有提示，共 {summary['decisions']} 个时点，其中 {summary['first_or_changed']} 次为首次建议或建议方向变化。",
        "",
        "每项证据在首次提示时列一次。可见轮表示最早看到它的时间。发出序号按助手请求的先后计算，归档序号按工具数组的位置计算。相同选择器可能来自不同投影，不能将整条查询当成重复。",
    ]
    for run, r in report["reviews"].items():
        lines.extend(
            [
                "",
                f"## {run}",
                "",
                "| 提示轮 | 可见轮 | 发出轮 | 发出序号 | 归档序号 | 来源 | 本次观察 | 下一步 |",
                "|---:|---:|---:|---:|---:|---|---|---|",
            ]
        )
        for note in r["notes"]:
            action = _ACTION[note["action"]] if note["action_changed"] else "继续核对"
            for k, label in _ROLE.items():
                for f in note[k]:
                    if not f["first_reference"]:
                        continue
                    lines.append(
                        f"| {note['decision']} | {f['visible_from']} | {f['turn']} | {f['issued']} | {f['call']} | {label} | {_detail(k, f)} | {action} |"
                    )
                    action = "同轮"
    lines.extend(
        [
            "",
            "以上证据不能确认失败请求的实际接收端或报价方法是否执行。需要用同一请求核对原连接到达的进程、注册的服务与方法入口。新连接恢复无法代替这项核对。未改动历史请求、报告或评分。",
            "",
        ]
    )
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        report = collect()
        print(json.dumps(report, sort_keys=True) if args.json else render(report))
    except (
        ValueError,
        KeyError,
        TypeError,
        OSError,
        IndexError,
        AttributeError,
        RecursionError,
        OverflowError,
    ):
        parser.exit(2, "Cannot verify the original quote decisions.\n")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf8")
    main()
