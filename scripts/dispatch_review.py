"""Review one unsent batch, a recorded decision or the FL learning set without executing any tools."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import trajectory_cost
from triage import dispatch_review, grading_feedback, holmes_io

_LIMIT = 64 * 1024 * 1024
_TOPICS = {
    "log_filter": "日志筛选",
    "log_retry": "空页重试",
    "log_repeat": "同参数重查",
    "log_time": "日志时间窗",
    "log_target": "日志目标 Pod",
    "log_envelope": "日志参数嵌套",
    "table_columns": "表格列",
    "table_retry": "容器下标复查",
    "endpoint": "EndpointSlice",
    "arguments": "请求参数",
    "query_static": "查询写法",
}


def _require(ok):
    if not ok:
        raise ValueError("cannot verify pending requests")


def _inputs(args):
    if args.stdin:
        data = sys.stdin.buffer.read(_LIMIT + 1)
        _require(len(data) <= _LIMIT)
        yield None, holmes_io.parse_json(data.decode("utf8"))
        return
    src = trajectory_cost.DEFAULT
    if args.run is not None:
        name = args.run + ".json"
        _require(name in trajectory_cost.FILES)
        src = src / name
    paths = trajectory_cost.sources(src)
    expected = (name,) if args.run is not None else trajectory_cost.FILES
    _require(tuple(p.name for p in paths) == expected)
    for path in paths:
        record = holmes_io.read_response(path)
        _require(not grading_feedback.FIELDS.intersection(record))
        _require(type(record.get("num_compactions", 0)) is int and not record.get("num_compactions"))
        messages = holmes_io.history(record)
        if getattr(args, "answer_context", False):
            yield path.stem, {"messages": messages, "prompt": record.get("prompt")}
        else:
            yield path.stem, messages


def _decisions(messages, turn, *, static_checks=False, address_states=False):
    _require(isinstance(messages, list))
    number = 0
    for i, msg in enumerate(messages):
        _require(
            isinstance(msg, dict) and msg.get("role") in ("assistant", "user", "system", "developer", "tool")
        )
        if msg.get("role") != "assistant":
            continue
        number += 1
        if turn is None or number == turn:
            batch = dispatch_review.plan(messages[: i + 1], static_checks=static_checks, address_states=address_states)
            _require(batch.state != "invalid" and batch.turn == number)
            yield batch.summary()
            if turn is not None:
                return
    _require(turn is None and number > 0)


def report(args):
    """Buffer safe summaries until every selected prefix has been verified."""
    _require(args.turn is None or (type(args.turn) is int and args.turn >= 1 and not args.learn))
    counts = {
        "runs": 0,
        "with_notices": 0,
        "decisions": 0,
        "batches": 0,
        "requests": 0,
        "notices": 0,
        "previews": 0,
    }
    categories, reviews = Counter(), []
    address_states = getattr(args, "address_states", False)
    static_checks = getattr(args, "static_checks", False) or address_states
    for label, messages in _inputs(args):
        counts["runs"] += 1
        found = False
        for row in _decisions(messages, args.turn, static_checks=static_checks, address_states=address_states):
            items = row["items"]
            counts["decisions"] += 1
            counts["batches"] += int(bool(row["batch_size"]))
            counts["requests"] += row["batch_size"]
            counts["notices"] += len(items)
            counts["previews"] += sum(item["action"] == "preview" for item in items)
            categories.update(item["category"] for item in items)
            found |= bool(items)
            if items or args.turn is not None:
                reviews.append({**row, "run": label} if label else row)
        counts["with_notices"] += int(found)
    _require(counts["runs"])
    data = {"version": 1, "counts": counts, "categories": dict(sorted(categories.items())), "reviews": reviews}
    if static_checks:
        data.update(version=2, static_checks=True)
    if address_states:
        data.update(version=3, address_states=True)
    return data


def render(data):
    counts = data["counts"]
    lines = [
        (
            f"已检查 {counts['runs']} 份记录的 {counts['decisions']} 个决策点，"
            f"共 {counts['batches']} 批、{counts['requests']} 个工具请求。"
        ),
        (
            f"其中 {counts['notices']} 个请求有提醒，{counts['previews']} 个有本地修正稿。"
            "只按发出顺序编号。未执行或更改查询，没有提醒也不能证明请求正确。"
        ),
    ]
    if data.get("static_checks"):
        lines.append("已检查查询写法。首次发出前只能提示风险，不能确定执行结果。")
    for row in data["reviews"]:
        prefix = row["run"] + " " if "run" in row else ""
        lines.extend(["", f"{prefix}第 {row['turn']} 轮，待发 {row['batch_size']} 个请求"])
        if not row["items"]:
            lines.append("本轮没有工具请求。" if row["state"] == "empty" else "本批未触发提示。")
        for item in row["items"]:
            action = "可预览" if item["action"] == "preview" else "需核对"
            prior = "、".join(str(n) for n in item["prior"])
            basis = f"，参考第 {prior} 个请求" if prior else ""
            lines.append(
                f"- 本批第 {item['position']} 项，全程第 {item['issued']} 个请求{basis}。"
                f"{_TOPICS[item['category']]} · {action}。{item['advice']}"
            )
    return "\n".join(lines)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    inputs = cli.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--stdin", action="store_true", help="read a UTF-8 array of visible messages or a prompt/messages object for --answer-context")
    inputs.add_argument("--jsonl", action="store_true", help="read and flush one full prefix per line")
    inputs.add_argument("--run", metavar="FL04-r3", help="one learning run ID")
    inputs.add_argument("--learn", action="store_true", help="the complete FL learning cohort")
    cli.add_argument("--turn", type=int, help="one assistant decision, starting at 1 (single input only)")
    cli.add_argument("--json", action="store_true", help="emit only a public JSON summary")
    cli.add_argument(
        "--static-checks",
        action="store_true",
        help="check projections, selectors, log time windows and prior Pod inventories and deletion events",
    )
    cli.add_argument(
        "--compare-replies",
        action="store_true",
        help="compare the original FL checks and verified reply hints against frozen grades",
    )
    cart = cli.add_mutually_exclusive_group()
    cart.add_argument(
        "--answer-format", action="store_true",
        help="compare report readers and locate potential punctuation issues without editing a message",
    )
    cart.add_argument(
        "--answer-context", action="store_true",
        help="locate surrounding wording for review without printing private answer text",
    )
    cart.add_argument("--answer-scope", action="store_true", help="check a secondary cause against visible latency counts and failure records")
    cart.add_argument(
        "--cart-claim", action="store_true", help="check one pending final answer for a cart count hint"
    )
    cart.add_argument(
        "--cart-check", nargs="+", metavar="VALUE",
        help="check one explicit RPC against the issue number and every completion line in a cart burst",
    )
    cli.add_argument(
        "--address-states",
        action="store_true",
        help="include static checks and warn about unfiltered addresses labeled ready",
    )
    cli.add_argument(
        "--verified-step", nargs="?", choices=("current", "with-links", "with-checks"), const="current",
        help="with --jsonl, check this phase. with-links includes first follow-ups. with-checks adds answer checks too",
    )
    cli.add_argument(
        "--verified-batch", nargs="?", choices=("current", "with-first"), const="current",
        help="with --jsonl, verify a completed {messages, compacted:false} prefix, optionally also its earliest affected batch",
    )
    cli.add_argument(
        "--incident-scope",
        action="store_true",
        help="with --jsonl, check visible refusals against the user's initial latency complaint",
    )
    cli.add_argument(
        "--population-scope",
        action="store_true",
        help="with --jsonl, compare business completions and duration ranks to the original monitor summary",
    )
    cli.add_argument(
        "--monitor-scope",
        action="store_true",
        help="with --jsonl, check completed tool histories before the next model response",
    )
    cli.add_argument(
        "--paired-issues",
        action="store_true",
        help="with --jsonl, reconcile this completed batch with its own pre-dispatch warnings",
    )
    cli.add_argument(
        "--log-selection",
        action="store_true",
        help="with --jsonl, verify rows removed by a literal null exclusion in the latest completed batch",
    )
    args = cli.parse_args(argv)
    display = render
    try:
        modes = (
            args.monitor_scope, args.paired_issues, args.log_selection, args.population_scope, args.incident_scope,
            args.verified_batch is not None, args.verified_step is not None,
        )
        if any(modes):
            _require(sum(modes) == 1)
            _require(args.jsonl and not args.address_states and not args.json)
        if args.address_states:
            _require(
                not args.compare_replies and not args.cart_claim and args.cart_check is None
                and not args.answer_scope and not args.answer_context and not args.answer_format
            )
        if args.jsonl:
            _require(
                args.turn is None and not args.static_checks and not args.compare_replies
                and not args.cart_claim and args.cart_check is None and not args.answer_scope and not args.answer_context
                and not args.answer_format
            )
            from scripts import decision_stream

            return decision_stream.serve(
                sys.stdin.buffer, sys.stdout.buffer, limit=_LIMIT, address_states=args.address_states,
                monitor_scope=args.monitor_scope, paired_issues=args.paired_issues,
                log_selection=args.log_selection, population_scope=args.population_scope,
                incident_scope=args.incident_scope, verified_batch=args.verified_batch,
                verified_step=args.verified_step if args.verified_step in ("with-links", "with-checks") else args.verified_step is not None,
            )
        if args.answer_format:
            _require(not args.static_checks and not args.compare_replies)
            _require(not args.learn or args.turn is None)
            from scripts import answer_format_review

            data = answer_format_review.collect(_inputs(args), args.turn)
            display = answer_format_review.render
        elif args.cart_claim or args.cart_check is not None or args.answer_scope or args.answer_context:
            from scripts import cart_claim_review

            data = cart_claim_review.collect(args, _inputs(args))
            display = cart_claim_review.render
        elif args.compare_replies:
            _require(args.learn and args.turn is None)
            from scripts import dispatch_comparison

            data = dispatch_comparison.collect(static_checks=args.static_checks)
            display = dispatch_comparison.render
        else:
            data = report(args)
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        AttributeError,
        RecursionError,
        OverflowError,
    ):
        cli.exit(2, "Cannot verify the selected messages or turn.\n")
    print(json.dumps(data, allow_nan=False) if args.json else display(data))
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
