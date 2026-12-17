"""One prompt for review at most per original FL investigation, without changing its path."""

from __future__ import annotations

import argparse
import json
from collections import defaultdict

from scripts import dispatch_coverage, review_queue_audit, trajectory_cost
from triage import (
    decision_format,
    decision_review,
    decision_text,
    dispatch_budget,
    grading_feedback,
    holmes_io,
)

_require = dispatch_coverage._require
_PROFILES = {
    "isolated_fields": "同批无其他提醒的字段草稿",
    "answer_preview": "仅答复中的标点或措辞预览",
    "fields_or_answer": "上述字段或答复预览",
    "tool_preview": "同批仅一个可预览的工具草稿",
    "any_preview": "上述工具草稿或答复预览",
    "observer": "逐轮观察器的原有提示",
    "observer_or_preview": "观察器或任一预览",
    "including_structure": "再含答复结构差异",
}


def _signals(prefix, prompt):
    """Only the pending message and already visible replies can affect this turn."""
    note = decision_review.review(prefix)
    state = note["state"]
    _require(state in ("answer", "tools"))
    candidate = note["candidate"] or {}
    tool = candidate.get("state") == "candidate"
    isolated = tool and candidate["kind"] in dispatch_budget.PROJECTIONS and candidate["sibling_notices"] == 0
    observer = tool or any(
        note.get(k)
        for k in ("notices", "reply_issues", "cart_claim", "cart_gap", "symptom_check", "quote_check")
    )
    answer = structure = False
    if state == "answer":
        pending = {k: v for k, v in prefix[-1].items() if k != "token_count"}
        facts = decision_format.inspect(pending)
        _require(facts is not None and not tool)
        answer = (
            bool(facts["punctuation"]) or decision_text.preview(prefix[:-1], pending, prompt=prompt) is not None
        )
        structure = not (facts["scope_supported"] and facts["v4_filter"] is True)
    return (
        state,
        note["turn"],
        {
            "isolated_fields": isolated,
            "answer_preview": answer,
            "fields_or_answer": isolated or answer,
            "tool_preview": tool,
            "any_preview": tool or answer,
            "observer": observer,
            "observer_or_preview": observer or tool or answer,
            "including_structure": observer or tool or answer or structure,
        },
    )


def _freeze(raw):
    _require(not grading_feedback.FIELDS.intersection(raw))
    _require(type(raw.get("num_compactions", 0)) is int and not raw.get("num_compactions"))
    messages = holmes_io.evidence_history(raw)
    _require(messages and messages[-1]["role"] == "assistant")
    turns = 0
    choices = {key: [] for key in _PROFILES}
    for i, message in enumerate(messages):
        if message["role"] != "assistant":
            continue
        turns += 1
        state, turn, flags = _signals(messages[: i + 1], raw["prompt"])
        _require(turn == turns and (state == "answer") == (i == len(messages) - 1))
        _require(flags.keys() == choices.keys() and all(type(v) is bool for v in flags.values()))
        for key, hit in flags.items():
            if hit:
                choices[key].append(turn)
    usage, _ = trajectory_cost.audit(raw)
    # Each profile's only decision is the earliest hit. Additional hits
    # measure potential notifications on the untouched original path.
    return {
        "turns": turns,
        "first": {k: row[0] if row else None for k, row in choices.items()},
        "alerts": {k: len(row) for k, row in choices.items()},
        "total_tokens": usage["total_tokens"],
    }


def _cohort(screens, labels):
    _require(screens and screens.keys() == labels.keys())
    questions = defaultdict(list)
    for name, row in screens.items():
        base, _, repeat = name.partition("-")
        _require(repeat in ("r1.json", "r2.json", "r3.json"))
        questions[base].append(name)
        _require(type(labels[name]["passed"]) is bool and holmes_io.valid_counter(row["total_tokens"]))
        _require(type(row["turns"]) is int and row["turns"] >= 1)
        _require(row["first"].keys() == row["alerts"].keys() == _PROFILES.keys())
        for key, first in row["first"].items():
            count = row["alerts"][key]
            _require(holmes_io.valid_counter(count) and (count == 0) == (first is None))
            if first is not None:
                _require(type(first) is int and 1 <= first <= row["turns"] - count + 1)
    _require(len(questions) <= 8 and all(len(group) == 3 for group in questions.values()))
    return questions


def summarize(screens, labels):
    questions = _cohort(screens, labels)
    profiles = {}
    for key in _PROFILES:
        pool = {
            n: {"priority": r["first"][key] is not None, "total_tokens": r["total_tokens"]}
            for n, r in screens.items()
        }
        chosen = [n for n, r in pool.items() if r["priority"]]
        counts = review_queue_audit._counts(chosen, pool, labels)
        matched = review_queue_audit._matched(questions, counts, pool, labels)
        final = sum(screens[n]["first"][key] == screens[n]["turns"] for n in chosen)
        profiles[key] = {
            "alerts": sum(row["alerts"][key] for row in screens.values()),
            "first_at_tools": len(chosen) - final,
            "first_at_answer": final,
            **{k: counts[k] for k in ("questions", "runs", "passed", "failed")},
            "matched": {k: matched[k] for k in ("plans", "by_failures", "at_least")},
        }
    return {
        "runs": len(screens),
        "questions": len(questions),
        "turns": sum(row["turns"] for row in screens.values()),
        "failed": sum(not label["passed"] for label in labels.values()),
        "profiles": profiles,
    }


def collect():
    screens, labels, checks = dispatch_coverage._checked(_freeze)
    return {"version": 1, **checks, **summarize(screens, labels)}


def render(report):
    lines = [
        f"原有 {report['questions']} 题、{report['runs']} 份调查、{report['turns']} 轮，其中 {report['failed']} 份调查原未通过。",
        "按原路径统计每份调查第一次提醒。后续提示仅计入未限次列。",
        "| 提醒范围 | 未限次轮数 | 首次在工具轮 | 首次在答复 | 原通过 | 原未通过 | 同题同份数下覆盖相同或更多原未通过的组合 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for key, title in _PROFILES.items():
        row = report["profiles"][key]
        matched = row["matched"]
        lines.append(
            f"| {title} | {row['alerts']} | {row['first_at_tools']} | {row['first_at_answer']} |"
            f" {row['passed']} | {row['failed']} | {matched['at_least']}/{matched['plans']} |"
        )
    lines += [
        "",
        "每题保留原选中份数，穷举三次调查的所有等量选择，包括原选择。各行重叠。",
        "同题等量对照未匹配调查轮数或提醒时点。这些范围在同一批学习调查上比较，不能推断纠错收益或泛化效果。",
        "只衡量历史提示覆盖，未执行工具、重跑模型、改写答复或重新评分。原通过也可能有值得核对的问题。",
    ]
    return "\n".join(lines)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--json", action="store_true")
    args = cli.parse_args(argv)
    try:
        report = collect()
        print(json.dumps(report, sort_keys=True, allow_nan=False) if args.json else render(report))
    except Exception:  # noqa: BLE001 - local evidence and labels stay private
        cli.exit(2, "Could not compare original review signals.\n")


if __name__ == "__main__":
    main()
