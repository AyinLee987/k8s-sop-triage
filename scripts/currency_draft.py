"""Verify a two-citation currency timing draft in memory, exporting only the proposed wording."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import trajectory_cost
from triage import currency_draft, grading_feedback, holmes_io, trajectory


def audit(raw):
    if grading_feedback.FIELDS.intersection(raw):
        raise ValueError("unexpected feedback")
    trace = trajectory.review(raw)
    if trace["state"] not in ("review", "no_flags"):
        return {"state": "abstain"}
    proposal = currency_draft.plan(raw)
    if proposal is None:
        return {"state": "unchanged"}
    candidate = currency_draft.preview(raw, proposal)
    source = trajectory.parse_report(raw)
    restored = currency_draft.restore(raw, candidate)
    if not holmes_io._same_json(restored, source):
        raise ValueError("failed to restore")
    changes = []
    for edit in proposal["edits"]:
        _, i, _, j = edit["field"].split(".")
        new = candidate["root_causes"][int(i)]["evidence"]
        if new[int(j)] != edit["replacement"]:
            raise ValueError("unexpected replacement")
        changes.append({"field": edit["field"], "suggestion": edit["replacement"]})
        new[int(j)] = source["root_causes"][int(i)]["evidence"][int(j)]
    if len(changes) != 2 or not holmes_io._same_json(candidate, source):
        raise ValueError("unexpected fields")
    return {
        "state": "draft",
        "turn": proposal["report_turn"],
        "checked_pages": len(proposal["checked_calls"]),
        "calls": proposal["references"],
        "other_evidence": proposal["other_evidence"],
        "changes": changes,
    }


def collect():
    paths = trajectory_cost.sources(trajectory_cost.DEFAULT)
    if tuple(p.name for p in paths) != trajectory_cost.FILES:
        raise ValueError("incomplete cohort")
    runs = {p.stem: audit(holmes_io.read_response(p)) for p in paths}
    return {
        "version": 1,
        "summary": {
            "runs": len(runs),
            "states": dict(sorted(Counter(r["state"] for r in runs.values()).items())),
            "citations": sum(len(r.get("changes", [])) for r in runs.values()),
        },
        "runs": runs,
    }


def render(report):
    s = report["summary"]
    lines = [f"{s['runs']} 份调查，{s['states'].get('draft', 0)} 份有草稿，涉及 {s['citations']} 条证据。"]
    for name, row in report["runs"].items():
        if row["state"] != "draft":
            continue
        lines.append(f"\n{name} · 第 {row['turn']} 轮 · 已核验 {row['checked_pages']} 张相关回包")
        for change in row["changes"]:
            lines.extend([change["field"], change["suggestion"]])
        lines.append(f"其余 {row['other_evidence']} 条证据原样保留。根因和机制未改，仍需单独核查。")
    lines.append("\n仅在内存中核对替换及还原。原始报告和评分保持不变。")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        report = collect()
        print(json.dumps(report, sort_keys=True, allow_nan=False) if args.json else render(report))
    except (
        OSError,
        KeyError,
        ValueError,
        TypeError,
        IndexError,
        AttributeError,
        RecursionError,
        OverflowError,
    ):
        parser.exit(2, "Cannot check the currency citations and their source records.\n")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
