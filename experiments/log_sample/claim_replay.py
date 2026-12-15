"""Substitute a single synthetic exclusion in memory. Keep tool calls and logs fixed.

Never grade the substitution. No model, cluster, environment or answer key.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.trajectory_cost import DEFAULT, sources
from triage import log_coverage, visible_failures, wording
from triage.holmes_io import history, read_response
from triage.trajectory import review

CASES = {
    "paired": "日志无错误",
    "status": "日志无 HTTP 500",
    "other_code": "日志无 HTTP 503",
    "greater_than": "状态码大于 500 的请求数为 0",
    "different_cause": "日志中没有证据表明错误来自前端内部",
    "withdrawn": "日志无错误。这条结论已经撤回。",
}


def substitute(raw: dict, why: str) -> dict:
    """Produce a new terminal report. Do not expose the original diagnosis, grade or reasoning."""
    report = {"root_causes": [], "not_causes": [{"object": "frontend", "why": why}], "unexplained": []}
    text = json.dumps(report, ensure_ascii=False)
    key = "result" if "result" in raw else "analysis"
    messages = history(raw)
    if (
        not messages
        or not isinstance(messages[-1], dict)
        or messages[-1].get("role") != "assistant"
        or key not in raw
    ):
        raise ValueError("incomplete source record")
    projected = {**raw, key: text}
    for field in ("messages", "conversation_history"):
        if items := raw.get(field):
            projected[field] = [*items[:-1], {**items[-1], "content": text}]
    return projected


def _check(raw, original):
    trace = review(raw)
    if (
        trace["events"] != original["events"]
        or trace["turns"] != original["turns"]
        or trace["state"] == "abstain"
    ):
        raise ValueError("substitution changed the observations")
    coverage = log_coverage.inspect(raw, trace)
    plan = wording.plan(raw, trace, None, coverage, None)
    if not plan or not any(e["code"] == "visible_log_conflict" for e in plan["edits"]):
        return None
    preview = wording.preview(raw, plan)
    fact = coverage["items"][0]["counterexample"]
    return {
        **{
            k: fact[k]
            for k in ("call", "visible_from", "count", "measure", "completion_line", "error_line")
            if k in fact
        },
        "report_turn": trace["turns"],
        "suggestion": preview["fields"][0]["inserted"],
    }


def run(source=DEFAULT):
    results = []
    for path in sources(source):
        raw = read_response(path)
        trace = review(raw)
        if trace["state"] not in ("review", "no_flags"):
            results.append({"run": path.stem, "skipped": True})
            continue
        pages = visible_failures.inspect(raw, trace)
        results.append(
            {
                "run": path.stem,
                "original_flag": any(f["code"] == "visible_log_conflict" for f in trace["findings"]),
                "failure_pages": len(pages),
                "paired_pages": sum(p["paired_errors"] > 0 for p in pages),
                "synthetic": {label: _check(substitute(raw, text), trace) for label, text in CASES.items()},
            }
        )
    live = [row for row in results if not row.get("skipped")]
    return {
        "design": "synthetic_exclusions_fixed_visible_log_pages",
        "eligible": len(live),
        "skipped": len(results) - len(live),
        "original_flags": sum(row["original_flag"] for row in live),
        "synthetic_flags": {label: sum(row["synthetic"][label] is not None for row in live) for label in CASES},
        "statements": CASES,
        "runs": results,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    report = run()
    with args.out.open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(report, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    print(json.dumps({k: v for k, v in report.items() if k not in ("statements", "runs")}))


if __name__ == "__main__":
    main()
