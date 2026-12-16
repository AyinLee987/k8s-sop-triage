"""Offline context accounting for uncompressed FL pilot traces. Never export free-form input fields."""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from collections import Counter, defaultdict
from hashlib import sha256
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from triage import (
    cart_feedback,
    coach_feedback,
    endpoint_feedback,
    grading_feedback,
    holmes_io,
    log_arguments,
)
from triage.holmes_io import history, problem, read_response

FEEDBACK = {
    "cart": cart_feedback.MODE,
    "endpoint": endpoint_feedback.MODE,
    "log": log_arguments.HINT_MODE,
    "coach": coach_feedback.MODE,
    "coach-v2": coach_feedback.ARGUMENT_MODE,
}

DEFAULT = (
    Path(__file__).resolve().parents[1] / "results" / "holmes_batch" / "v4-learn-S0"
)
FILES = tuple(
    f"FL{i:02d}-r{j}.json" for i in (2, 3, 4, 5, 6, 7, 9, 10) for j in (1, 2, 3)
)
TOOLS = {
    "fetch_pod_logs",
    "fetch_skill",
    "kubernetes_tabular_query",
    "kubernetes_jq_query",
    "kubernetes_count",
    "boutique_pod_metrics",
    "TodoWrite",
}
ROLES = ("system", "user", "assistant", "tool")
FIELDS = (
    "prompt_tokens",
    "cached_tokens",
    "completion_tokens",
    "reasoning_tokens",
    "total_tokens",
)
TIME = re.compile(r"^\d{4}-\d\d-\d\d[T ]\d\d:\d\d:")


def sources(src):
    """Never enumerate sibling banks. A directory means the exact 24-run cohort, or select one pilot file."""
    for part in (src, *src.parents):
        if part.is_symlink() or getattr(part, "is_junction", lambda: False)():
            raise ValueError("unexpected linked path")
    files = [src / name for name in FILES] if src.is_dir() else [src]
    for path in files:
        if (
            path.name not in FILES
            or path.is_symlink()
            or not path.is_file()
            or path.stat().st_size > 64 * 1024 * 1024
        ):
            raise ValueError("incomplete FL pilot or unsupported file")
    return files


def _count(value):
    if type(value) is not int or value < 0:
        raise ValueError("invalid counter")
    return value


def _counters(data):
    usage = {field: _count(data[field]) for field in FIELDS}
    usage["uncached_input"] = usage["prompt_tokens"] - usage["cached_tokens"]
    if (
        usage["uncached_input"] < 0
        or usage["total_tokens"] != usage["prompt_tokens"] + usage["completion_tokens"]
        or usage["reasoning_tokens"] > usage["completion_tokens"]
    ):
        raise ValueError("inconsistent usage")
    return usage


def _usage(data):
    if _count(data["num_compactions"]) or _count(data["num_llm_calls"]) < 1:
        raise ValueError("only complete, uncompressed records are supported")
    usage = _counters(data)
    usage.update(llm_calls=data["num_llm_calls"], tool_turns=0, multi_tool_turns=0)
    # Provider call counters are separate from both cumulative costs and the context-size estimate.
    for field, value in _counters(data["metadata"]["usage"]).items():
        usage["last_" + field] = value
        if value > usage[field]:
            raise ValueError("single call exceeds cumulative usage")
    return usage


def _hash(value):
    return sha256(value.encode("utf-8")).digest()


def _timestamped_lines(body):
    """Compare exact bytes, including spacing. No timestamp stripping or reconstruction of events."""
    counts = Counter()
    for line in body.splitlines():
        if not line.lstrip().startswith("{"):
            continue
        try:
            item = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(item, dict) and any(
            isinstance(item.get(k), str) and TIME.match(item[k])
            for k in ("time", "ts", "timestamp", "@timestamp")
        ):
            counts[(_hash(line), len(line.encode("utf-8")))] += 1
    return counts


def _line_bytes(counts):
    return sum(size * n for (_, size), n in counts.items())


def _logs(row, params, body, history):
    # The same string from a different Pod must never be counted as a repeated read.
    if not all(
        isinstance(params.get(k), str) and params[k] for k in ("namespace", "pod_name")
    ):
        return
    scope = tuple(
        params.get(k) for k in ("namespace", "pod_name", "container", "container_name")
    )
    previous = history[scope]
    lines = _timestamped_lines(body)
    overlap = lines & previous
    # Keep at most the maximum previously observed multiplicity, not the sum of overlapping windows.
    previous |= lines
    row.update(
        json_lines=lines.total(),
        json_bytes=_line_bytes(lines),
        repeated_json_lines=overlap.total(),
        repeated_json_bytes=_line_bytes(overlap),
    )


def _request_keys(value):
    """A malformed argument string has identity, but it isn't a decoded object or an empty request."""
    if not isinstance(value, str):
        return None, None
    try:
        parsed = holmes_io.parse_object(value)
        encoded = json.dumps(
            parsed, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")
        ).encode("utf-8")
        return parsed, ("valid", encoded)
    except (ValueError, RecursionError, OverflowError):
        return None, ("invalid", value)


def _change(params, saved):
    if not isinstance(saved, dict):
        return "unavailable"
    if params is None:
        return "invalid"
    if holmes_io._same_json(params, saved):
        return "same"
    for left, right, state in ((params, saved, "drop_null"), (saved, params, "add_null")):
        if (
            right.keys() < left.keys()
            and all(left[key] is None for key in left.keys() - right.keys())
            and holmes_io._same_json({k: left[k] for k in right}, right)
        ):
            return state
    return "different"


def _relation(current, previous):
    if current is None or previous is None:
        return "unknown"
    if current[0] == previous[0] == "valid":
        return "equal" if current == previous else "different"
    return "same_invalid" if current == previous else "other_invalid"


def _compare_requests(rows, calls, sent):
    """Record first issuance in assistant order and independently explain each archive match."""
    keyed = {row["call"]: row for row in rows}
    first, identities = {}, {}
    for token, arguments in sent.items():
        number, call = calls[token]
        row = keyed[number]
        name = row["tool"]
        params, identity = _request_keys(arguments) if name in TOOLS else (None, None)
        identities[number] = identity
        change = _change(params, call["result"].get("params")) if identity else "unavailable"
        previous = 0
        if params is not None:
            key = (name, identity)
            previous = first.get(key, 0)
            first.setdefault(key, number)
        row.update(
            argument_change=change,
            prior_sent=previous,
            sent_same_turn=int(bool(previous) and keyed[previous]["turn"] == row["turn"]),
        )
    # The first matching reply can refer to a later issuance within one parallel batch.
    for row in rows:
        previous = row["prior_params"]
        row["prior_params_relation"] = (
            _relation(identities[row["call"]], identities[previous]) if previous else "none"
        )


def _request_summary(rows):
    return {
        "calls": len(rows),
        "argument_change": dict(sorted(Counter(r["argument_change"] for r in rows).items())),
        "prior_sent": sum(bool(r["prior_sent"]) for r in rows),
        "sent_same_turn": sum(r["sent_same_turn"] for r in rows),
        "prior_params_relation": dict(sorted(Counter(r["prior_params_relation"] for r in rows).items())),
    }


def audit(data, horizon=3, *, shared_skills=None, request_audit=False):
    """Expose only fixed labels, one-based positions and counters. No model result, argument or id export."""
    usage = _usage(data)
    _count(horizon)
    messages = history(data)
    if messages is None:
        raise ValueError("missing or ambiguous message history")
    decisions = usage["llm_calls"]
    calls = {}
    for i, call in enumerate(data["tool_calls"], 1):
        token = call["tool_call_id"]
        if not isinstance(token, str) or not token or token in calls:
            raise ValueError("ambiguous call id")
        calls[token] = (i, call)
    rows, roles = [], Counter()
    previous_requests, previous_returns, previous_pairs = {}, {}, {}
    log_history = defaultdict(Counter)
    pending, consumed = set(), set()
    sent = {}
    turn = 0
    for msg in messages:
        role = msg["role"]
        if role not in ROLES:
            raise ValueError("unexpected role")
        if role == "assistant":
            if pending:
                raise ValueError("missing tool response")
            turn += 1
            batch = msg.get("tool_calls") or []
            usage["tool_turns"] += bool(batch)
            usage["multi_tool_turns"] += len(batch) > 1
            for request in batch:
                token = request["id"]
                if (
                    token in pending
                    or token in consumed
                    or calls[token][1]["tool_name"] != request["function"]["name"]
                ):
                    raise ValueError("broken tool reference")
                pending.add(token)
                if request_audit:
                    sent[token] = request["function"].get("arguments")
        uses = decisions - turn
        size = _count(msg["token_count"])
        roles[role] += size * uses
        if role != "tool":
            continue
        token = msg["tool_call_id"]
        idx, call = calls[token]
        if token not in pending or uses < 1 or msg["name"] != call["tool_name"]:
            raise ValueError("tool response outside its decision")
        consumed.add(token)
        pending.remove(token)
        name = call["tool_name"]
        result = call["result"]
        status = result.get("status")
        if status not in ("success", "no_data", "error"):
            status = "other"
        params = result.get("params")
        row = {
            "call": idx,
            "turn": turn,
            "tool": name if name in TOOLS else "other",
            "status": status,
            "tokens_once": size,
            "uses": uses,
            "exposure": size * uses,
            "reused": size * (uses - 1),
            "past_horizon": size * max(0, uses - horizon),
            "matched": 0,
            "prior_params": 0,
            "prior_body": 0,
            "prior_pair": 0,
            "body_same_turn": 0,
            "json_lines": 0,
            "repeated_json_lines": 0,
            "json_bytes": 0,
            "repeated_json_bytes": 0,
        }
        rows.append(row)
        if not isinstance(params, dict) or name not in TOOLS:
            continue
        param_key = (
            name,
            _hash(json.dumps(params, sort_keys=True, separators=(",", ":"))),
        )
        row["prior_params"] = previous_requests.get(param_key, 0)
        previous_requests.setdefault(param_key, idx)
        body = result.get("data")
        # Metadata and the invocation id are in the message header. Only compare the data when it really
        # reached the model in full, without trimming, normalizing timestamps or guessing omitted output.
        if (
            status != "success"
            or not isinstance(body, str)
            or not body.strip()
            or not isinstance(msg.get("content"), str)
            or not msg["content"].endswith(body)
        ):
            continue
        row["matched"] = 1
        body_key = (name, _hash(body))
        row["prior_body"], earlier_turn = previous_returns.get(body_key, (0, 0))
        row["body_same_turn"] = int(earlier_turn == turn)
        previous_returns.setdefault(body_key, (idx, turn))
        pair = (param_key, body_key)
        row["prior_pair"] = previous_pairs.get(pair, 0)
        previous_pairs.setdefault(pair, idx)
        if name == "fetch_pod_logs":
            _logs(row, params, body, log_history)
        elif name == "fetch_skill" and shared_skills is not None:
            shared_skills[body_key] += 1
    if pending or len(consumed) != len(calls) or turn != decisions:
        raise ValueError("incomplete message history")
    if request_audit:
        _compare_requests(rows, calls, sent)
    # This is a diagnostic check, not an assertion that provider tokens equal the harness estimate.
    usage.update({role + "_exposure": roles[role] for role in ROLES})
    usage["message_exposure"] = sum(roles.values())
    usage["last_tool_context"] = _count(data["metadata"]["tokens"]["tools_tokens"])
    usage["tool_context_mismatches"] = int(
        usage["last_tool_context"] != sum(row["tokens_once"] for row in rows)
    )
    return usage, rows


def _totals(rows):
    basic = (
        "tokens_once",
        "uses",
        "exposure",
        "reused",
        "past_horizon",
        "matched",
        "json_lines",
        "json_bytes",
        "repeated_json_lines",
        "repeated_json_bytes",
    )
    totals = {key: sum(r[key] for r in rows) for key in basic}
    for key in (
        "prior_params",
        "prior_body",
        "prior_pair",
        "repeated_json_lines",
        "body_same_turn",
    ):
        totals[key + "_calls"] = sum(bool(r[key]) for r in rows)
    for status in ("success", "no_data", "error", "other"):
        totals[status] = sum(r["status"] == status for r in rows)
    totals.update(
        calls=len(rows),
        unsuccessful_exposure=sum(
            r["exposure"] for r in rows if r["status"] != "success"
        ),
        fully_repeated_json_calls=sum(
            0 < r["json_lines"] == r["repeated_json_lines"] for r in rows
        ),
    )
    return totals


def analyze(src, horizon=3, *, feedback=None, request_audit=False):
    """Require a single explicitly selected policy before accumulating any of its tool costs."""
    if feedback is not None and (not isinstance(feedback, str) or feedback not in FEEDBACK):
        raise ValueError("unsupported feedback group")
    expected = FEEDBACK.get(feedback, grading_feedback.NONE)
    labels = {"feedback_mode": expected} if feedback else {}
    runs, rows, assignments = {}, [], {}
    usage, skills = Counter(), Counter()
    for path in sources(src):
        data = read_response(path)
        fields = grading_feedback.verified_assignment(data)
        if grading_feedback.version(fields) != expected:
            raise ValueError("feedback group differs from requested cohort")
        if feedback and (
            data.get("prompt_version") != "v4"
            or data.get("usage_incomplete", False) is not False
            or data.get("record_only")
            or problem(data)
        ):
            raise ValueError("expected a complete V4 experiment answer")
        run_usage, events = audit(data, horizon, shared_skills=skills, request_audit=request_audit)
        usage.update(run_usage)
        rows.extend({"run": path.stem, **labels, **row} for row in events)
        runs[path.stem] = {"usage": run_usage, "tools": _totals(events)}
        if feedback:
            assignments[path.stem] = fields
            runs[path.stem]["feedback"] = {"mode": expected, **grading_feedback.exposure({path.stem: fields})}
    tools = {
        name: _totals([r for r in rows if r["tool"] == name])
        for name in sorted({r["tool"] for r in rows})
    }
    summary = {
        "runs": len(runs),
        "horizon": horizon,
        "usage": dict(usage),
        "tools": tools,
        "all_tools": _totals(rows),
        "skill_bodies": {"total": skills.total(), "distinct": len(skills)},
        "by_run": runs,
    }
    if feedback:
        summary["feedback"] = {"mode": expected, **grading_feedback.exposure(assignments)}
    if request_audit:
        summary["request_audit"] = _request_summary(rows)
    return summary, rows


def markdown(report, rows):
    u, all_tools, skills = report["usage"], report["all_tools"], report["skill_bodies"]
    lines = [
        "# FL 工具历史用量",
        "",
        f"共 {report['runs']} 条轨迹，{u['llm_calls']:,} 次模型调用。下表是运行记录中的用量。",
        "",
        "| 范围 | 输入 | 缓存命中（输入子集） | 未命中输入 | 输出 | 合计 |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    if group := report.get("feedback"):
        note = f"工具提示实验 `{group['mode']}`。"
        if "verified_hints" in group:
            note += f"{group['runs_with_hints']} 份调查中共核实 {group['verified_hints']} 条提示。"
        lines[2:2] = [note + "按启用的模式统计，包含未触发提示的调查。仅核对所选文件。", ""]
    for title, prefix in (("完整运行累计", ""), ("每条轨迹最后一次调用之和", "last_")):
        prompt, cached, completion, _, total = (u[prefix + k] for k in FIELDS)
        lines.append(
            f"| {title} | {prompt:,} | {cached:,} | {prompt - cached:,} | {completion:,} | {total:,} |"
        )
    lines.extend(
        [
            "",
            f"其中有 {u['tool_turns']} 轮发起工具请求，{u['multi_tool_turns']} 轮同时请求多个工具。",
            f"工具返回按状态分为成功 {all_tools['success']}，无数据 {all_tools['no_data']}，错误 {all_tools['error']}，其他 {all_tools['other']}。",
            "",
            "## 按工具拆解上下文",
            "",
            f"使用消息 token_count 估算。首次进入下一轮算一次，之后每轮重复携带另计。最后一列统计第 {report['horizon']} 次使用之后的部分。",
            f"全角色消息累计估算为 {u['message_exposure']:,}。工具消息只算一次与末次工具上下文大小不符的轨迹有 {u['tool_context_mismatches']} 条。",
            "这些估计不能与上表相加，也无法确定各工具的缓存命中量或金额。",
            "",
            "| 工具 | 调用次数 | 每条返回只算一次 | 累计携带 | 其中重复携带 | 超出观察轮数 |",
            "|---|---:|---:|---:|---:|---:|",
        ]
    )
    for name, row in sorted(
        report["tools"].items(), key=lambda pair: -pair[1]["exposure"]
    ) + [("合计", all_tools)]:
        lines.append(
            f"| {name} | {row['calls']} | {row['tokens_once']:,} | {row['exposure']:,} | "
            f"{row['reused']:,} | {row['past_horizon']:,} |"
        )
    lines.extend(
        [
            "",
            "## 可以进一步核对的重复",
            "",
            (
                f"在 {all_tools['matched']} 条可核对的完整成功返回中，{all_tools['prior_body_calls']} 条与同轨迹同工具的早先正文重复，"
                f"其中 {all_tools['prior_pair_calls']} 条同时满足参数相同。动态时间窗仍需重新取证。"
            ),
            (
                f"同一轨迹和 Pod 范围内，带时间戳的 JSON 行重复 {all_tools['repeated_json_lines']:,} / {all_tools['json_lines']:,} 行，"
                f"重复字节占 {all_tools['repeated_json_bytes']:,} / {all_tools['json_bytes']:,}。这个统计不覆盖纯文本日志。"
            ),
            f"跨所选轨迹合计有 {skills['total']} 条完整技能返回，包含 {skills['distinct']} 种正文。",
            "",
        ]
    )
    if review := report.get("request_audit"):
        changes, matches = review["argument_change"], review["prior_params_relation"]
        lines.extend(
            [
                "### 发出的请求与归档是否一致",
                "",
                (
                    f"按发送顺序有 {review['prior_sent']} 次同工具、同解码参数的请求，其中 {review['sent_same_turn']} 次在同轮。"
                    f"按回包顺序有 {all_tools['prior_params_calls']} 次归档同参，其中 {matches.get('equal', 0)} 次能核实请求也相同。"
                ),
                (
                    f"原参数与归档相同 {changes.get('same', 0)} 次，只省略空值 {changes.get('drop_null', 0)} 次，"
                    f"只增加空值 {changes.get('add_null', 0)} 次，其他变化 {changes.get('different', 0)} 次，"
                    f"无法解析为对象 {changes.get('invalid', 0)} 次，无法比较 {changes.get('unavailable', 0)} 次。"
                ),
                "两次参数解析失败都可能留下空对象。仅凭归档同参不能判断重复执行或可节省费用。",
                "",
            ]
        )
    repeats = [r for r in rows if r["prior_body"] or r["prior_params"]]
    if repeats:
        lines.extend(
            [
                "以下最多列出十条重复候选。编号从 1 开始，横线表示未找到匹配。相同参数包括重试，不能据此跳过调用。",
                "",
                "| 轨迹 | 调用序号 | 工具 | 状态 | 首次同参编号 | 首次同正文编号 |",
                "|---|---:|---|---|---:|---:|",
            ]
        )
        for row in repeats[:10]:
            lines.append(
                f"| {row['run']} | {row['call']} | {row['tool']} | {row['status']} | "
                f"{row['prior_params'] or '-'} | {row['prior_body'] or '-'} |"
            )
        lines.append("")
    lines.extend(
        [
            "## 累计携带量最高的十条工具返回",
            "",
            "| 轨迹 | 决策轮 | 调用序号 | 工具 | 后续请求数 | 累计携带估计 |",
            "|---|---:|---:|---|---:|---:|",
        ]
    )
    for row in sorted(rows, key=lambda r: -r["exposure"])[:10]:
        lines.append(
            f"| {row['run']} | {row['turn']} | {row['call']} | {row['tool']} | "
            f"{row['uses']} | {row['exposure']:,} |"
        )
    return "\n".join(lines) + "\n"


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument(
        "source",
        type=Path,
        nargs="?",
        default=DEFAULT,
        help="full FL pilot directory or a single pilot file",
    )
    cli.add_argument("--out", type=Path, required=True, help="new directory")
    cli.add_argument("--request-audit", action="store_true", help="compare issued arguments with stored params")
    cli.add_argument(
        "--feedback", choices=tuple(FEEDBACK),
        help="analyze only a matching V4 tool feedback experiment (default: no feedback)",
    )
    cli.add_argument(
        "--horizon",
        type=int,
        default=3,
        help="count exposure beyond this many model calls",
    )
    args = cli.parse_args(argv)
    try:
        report, rows = analyze(args.source, args.horizon, feedback=args.feedback, request_audit=args.request_audit)
        args.out.mkdir(parents=True, exist_ok=False)
        (args.out / "summary.json").write_text(
            json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n"
        )
        (args.out / "report.md").write_text(
            markdown(report, rows), encoding="utf-8", newline="\n"
        )
        with (args.out / "calls.csv").open("x", encoding="utf-8", newline="") as out:
            if rows:
                writer = csv.DictWriter(
                    out, fieldnames=list(rows[0]), lineterminator="\n"
                )
                writer.writeheader()
                writer.writerows(rows)
    except (
        OSError,
        KeyError,
        TypeError,
        ValueError,
        RecursionError,
        AttributeError,
    ) as exc:
        cli.exit(
            2,
            f"Cannot audit this cohort ({type(exc).__name__}). Check input, feedback group and output directory.\n",
        )
    print(
        json.dumps(
            {
                "runs": report["runs"],
                **({"feedback": report["feedback"]} if "feedback" in report else {}),
                **({"request_audit": report["request_audit"]} if args.request_audit else {}),
                "usage": report["usage"],
                "all_tools": report["all_tools"],
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
